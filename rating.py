"""
Движок рейтинга.

Главный принцип проекта: балл считается ТОЛЬКО из данных, по опубликованным
весам, одинаково для всех — включая продукт владельца сайта. Ручного
переопределения балла в системе не существует: в модели Provider нет поля
«поправка», а рекламная таблица (AdSlot) вообще не связана с полями score_*.

Если JustHost по формуле выходит пятым — публикуется пятым. Это не
самоограничение ради приличия, а то, за что сайту вообще будут верить: людям,
поисковикам и языковым моделям.

Веса лежат в базе (таблица settings), потому что страница «Методология» должна
показывать ровно те числа, по которым реально идёт расчёт, а не копию в тексте,
которая может разойтись с кодом.
"""
from datetime import datetime, timedelta

from models import Provider, Setting
from catalog import PUBLIC_PROVIDER_NAMES

# Веса по умолчанию. Сумма = 100.
DEFAULT_WEIGHTS = {
    "price": 25,          # цена за нормализованную конфигурацию
    "uptime": 20,         # подтверждённый аптайм / история аварий
    "network": 15,        # собственность сети (ASN, IPv4, ЦОД, точки обмена)
    "latency": 15,        # сеть и задержки (замеры RIPE Atlas)
    "reviews": 15,        # отзывы, вес падает с давностью
    "transparency": 10,   # публичный SLA, статус-страница, условия возврата
}

# Единый обязательный пул общего рейтинга. Эти показатели должны быть
# заполнены для КАЖДОГО провайдера одним способом. Провайдер с пробелом
# остаётся в каталоге, но место ему не присваивается.
# uptime включает публичный SLA и историю подтверждённых инцидентов.
COMMON_POOL = ("price", "uptime", "network", "reviews")

WEIGHT_LABELS = {
    "price": "Цена за нормализованную конфигурацию",
    "uptime": "Подтверждённый аптайм и история аварий",
    "network": "Собственность сети (ASN, IP-адреса, ЦОД, точки обмена)",
    "latency": "Сеть и задержки",
    "reviews": "Отзывы (вес снижается с давностью)",
    "transparency": "Прозрачность (SLA, статус-страница, возврат)",
}

# Эталонная конфигурация, по которой сравниваются цены разных провайдеров.
# Без нормализации сравнение цен бессмысленно: у всех разная нарезка тарифов.
REFERENCE_CONFIG = {"vcpu": 1, "ram_gb": 2, "disk_gb": 20}


def get_weights(session) -> dict:
    rows = {s.key: s.value for s in session.query(Setting).all()}
    out = {}
    for k, default in DEFAULT_WEIGHTS.items():
        try:
            out[k] = float(rows.get(f"weight_{k}", default))
        except (TypeError, ValueError):
            out[k] = default
    return out


def save_weights(session, weights: dict) -> None:
    for k, v in weights.items():
        key = f"weight_{k}"
        row = session.get(Setting, key)
        if row:
            row.value = str(v)
        else:
            session.add(Setting(key=key, value=str(v)))
    session.commit()


# ─────────────────────────────────────────────────────────────────────────
#  Отдельные критерии. Каждый возвращает 0..10 или None (нет данных).
# ─────────────────────────────────────────────────────────────────────────
def _normalized_price(p: Provider):
    """Цена за эталонную конфигурацию.

    Идеального совпадения тарифа с эталоном почти никогда нет, поэтому берём
    ближайший по ресурсам план и приводим его цену к эталону пропорционально
    объёму RAM — самому «дорогому» ресурсу в VPS. Метод грубый, но одинаковый
    для всех и воспроизводимый, а это важнее мнимой точности.
    """
    best, best_dist = None, None
    for plan in p.plans:
        if not plan.price_rub or not plan.ram_gb:
            continue
        dist = (abs((plan.ram_gb or 0) - REFERENCE_CONFIG["ram_gb"]) * 2
                + abs((plan.vcpu or 1) - REFERENCE_CONFIG["vcpu"]))
        if best_dist is None or dist < best_dist:
            best, best_dist = plan, dist
    if not best:
        return None
    ratio = REFERENCE_CONFIG["ram_gb"] / best.ram_gb
    return best.price_rub * ratio


def score_price(p: Provider, market: dict):
    """Дешевле рынка — выше балл. Медиана рынка = 5 баллов."""
    own = _normalized_price(p)
    median = market.get("median_price")
    if not own or not median:
        return None
    # Вдвое дешевле медианы → 10; вдвое дороже → 0.
    ratio = own / median
    return max(0.0, min(10.0, 10.0 - (ratio - 0.5) * (10.0 / 1.5)))


def score_uptime(p: Provider, market: dict):
    """Числовой SLA минус штраф за фактические аварии за последний год."""
    if p.uptime_sla is None and not p.incidents:
        # Документ проверен, но числовой гарантии в нём нет: это не пробел
        # нашей базы, а нулевая сила публичного обязательства провайдера.
        if p.sla_checked_at and p.uptime_sla_source_url:
            return 0.0
        return None
    base = 5.0
    if p.uptime_sla is not None:
        # 99.0% → 2 балла, 99.9% → 7, 99.99% → 9.
        base = min(10.0, max(0.0, (p.uptime_sla - 98.5) * 5.0))
    cutoff = datetime.utcnow() - timedelta(days=365)
    weights = {"outage": 1.5, "major": 1.0, "minor": 0.3}
    penalty = sum(weights.get(i.severity, 0.5) for i in p.incidents
                  if i.started_at and i.started_at >= cutoff)
    return max(0.0, base - penalty)


def score_network(p: Provider, market: dict):
    """Своя сеть против ресейла — наш уникальный критерий.

    Считается из твёрдых данных RIPEstat и PeeringDB: сколько адресов реально
    анонсирует ASN, в скольких ЦОД и точках обмена присутствует сеть. Спрятать
    это нельзя, и никто в нише этого не показывает.
    """
    # Судим по объёму реально анонсируемых адресов, а НЕ по наличию поля asn.
    # У провайдера с несколькими автономными системами след приходит
    # агрегированным, без одного номера — и проверка «нет asn → ресейл»
    # объявляла бы ресейлером крупную сеть. Такая ошибка на публичном сайте
    # это ложное утверждение о компании, поэтому опорный признак — адреса.
    state = p.network_state
    if state == "unknown":
        # Не проверяли — критерий исключается из расчёта. Штрафовать за
        # то, что мы сами чего-то не собрали, нельзя.
        return None
    if state == "resale":
        # Проверили и своих анонсов не нашли — содержательный факт,
        # поэтому низкий балл, а не «нет данных».
        return 2.0
    ips = p.v4_ips or 0
    # Логарифмическая шкала: 1 000 адресов → ~3, 100 000 → ~8.
    import math
    ip_score = min(8.0, max(0.0, (math.log10(ips) - 2.0) * 2.5))
    infra_bonus = min(2.0, (p.fac_count or 0) * 0.15 + (p.ix_count or 0) * 0.2)
    return min(10.0, ip_score + infra_bonus)


def score_latency(p: Provider, market: dict):
    """Задержки по замерам RIPE Atlas.

    Пока не подключено: замеры должны идти с независимых зондов RIPE Atlas,
    а не с нашего железа — иначе это конфликт интересов, и его справедливо
    разнесут. Возвращаем None, критерий исключается из расчёта и об этом
    честно написано на странице «Методология».
    """
    return None


def score_reviews(p: Provider, market: dict):
    """Агрегированная внешняя оценка из одинакового пула площадок.

    Собственные отзывы HostMetrics показываются на карточке, но не входят
    в балл: новый сайт не должен давать JustHost преимущество за счёт
    собственного канала сбора.
    """
    rows = [r for r in p.external_ratings if r.review_count > 0]
    if not rows:
        return None
    count = sum(r.review_count for r in rows)
    avg = sum(r.score * r.review_count for r in rows) / count
    return avg * 2.0                 # 1..5 → 2..10


def score_transparency(p: Provider, market: dict):
    """Чеклист: публичный SLA, статус-страница, условия возврата."""
    checks = [p.has_sla, p.has_status_page, p.has_refund_policy]
    return sum(1 for c in checks if c) / len(checks) * 10.0


CRITERIA = {
    "price": score_price,
    "uptime": score_uptime,
    "network": score_network,
    "latency": score_latency,
    "reviews": score_reviews,
    "transparency": score_transparency,
}


# ─────────────────────────────────────────────────────────────────────────
#  Пересчёт
# ─────────────────────────────────────────────────────────────────────────
def _market_stats(providers) -> dict:
    prices = [x for x in (_normalized_price(p) for p in providers) if x]
    median = None
    if prices:
        prices.sort()
        mid = len(prices) // 2
        median = (prices[mid] if len(prices) % 2
                  else (prices[mid - 1] + prices[mid]) / 2)
    return {"median_price": median}


def recompute_all(session) -> int:
    """Пересчитать баллы всех провайдеров. Возвращает число обновлённых.

    Критерии без данных исключаются, а веса оставшихся пропорционально
    перенормируются — иначе провайдер выглядел бы хуже просто потому, что мы
    чего-то о нём не собрали. Отсутствие данных не должно быть наказанием.
    """
    weights = get_weights(session)
    all_providers = session.query(Provider).all()
    providers = [p for p in all_providers if p.name in PUBLIC_PROVIDER_NAMES]
    for p in all_providers:
        if p.name not in PUBLIC_PROVIDER_NAMES:
            p.score_total = None
            p.rating_computed_at = datetime.utcnow()
    market = _market_stats(providers)

    for p in providers:
        raw = {}
        for key, fn in CRITERIA.items():
            val = fn(p, market)
            if val is not None:
                raw[key] = max(0.0, min(10.0, val))

        p.score_price = raw.get("price")
        p.score_uptime = raw.get("uptime")
        p.score_network = raw.get("network")
        p.score_latency = raw.get("latency")
        p.score_reviews = raw.get("reviews")
        p.score_transparency = raw.get("transparency")

        # Никакой индивидуальной перенормировки: общий балл появляется
        # только при полном одинаковом пуле данных.
        eligible = all(k in raw for k in COMMON_POOL)
        total_w = sum(weights[k] for k in COMMON_POOL)
        p.score_total = (
            round(sum(raw[k] * weights[k] for k in COMMON_POOL) / total_w, 2)
            if eligible and total_w else None
        )
        p.rating_computed_at = datetime.utcnow()

    session.commit()
    return len(providers)


def explain(p: Provider, weights: dict) -> list[dict]:
    """Построчная расшифровка балла для страницы провайдера.

    Показываем открыто, как получился балл — включая наш собственный продукт.
    Это то, что отличает честный рейтинг от нарисованного.
    """
    rows = []
    scores = {
        "price": p.score_price, "uptime": p.score_uptime,
        "network": p.score_network, "latency": p.score_latency,
        "reviews": p.score_reviews, "transparency": p.score_transparency,
    }
    active = {k: weights[k] for k in COMMON_POOL}
    total_w = sum(active.values()) or 1
    for key, label in WEIGHT_LABELS.items():
        val = scores.get(key)
        rows.append({
            "label": label,
            "score": val,
            "weight": weights[key],
            "effective_weight": (round(active[key] / total_w * 100)
                                 if key in active else 0),
            "no_data": val is None,
            "in_common_pool": key in COMMON_POOL,
        })
    return rows
