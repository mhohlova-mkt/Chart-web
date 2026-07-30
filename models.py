"""
Модель данных агрегатора.

Структура повторяет то, что вскрыто у free-hosting.ru обратным инжинирингом
(4 сущности + 4 классификатора), плюс наши уникальные блоки, которых нет ни у
одного конкурента в нише: инфраструктурный след (ASN/IPv4/IX), история цен,
история аварий.

ВАЖНО про приватность: сюда заливается ТОЛЬКО публично наблюдаемая информация
о провайдерах. Внутренние финансовые показатели компаний в эту базу не
попадают.
"""
from datetime import datetime, date

from sqlalchemy import (
    Column, Integer, String, Float, Boolean, Text, Date, DateTime,
    ForeignKey, Table, UniqueConstraint,
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


# ─────────────────────────────────────────────────────────────────────────
#  КЛАССИФИКАТОРЫ — механизм программатик-страниц
# ─────────────────────────────────────────────────────────────────────────
# Главное открытие обратного инжиниринга: 167 «SEO-лендингов» образца — это не
# написанные руками страницы, а архивы терминов классификаторов. Один шаблон +
# данные = сотни страниц. Здесь тот же механизм: /vps/{locations.slug}/ и т.д.

provider_locations = Table(
    "provider_locations", Base.metadata,
    Column("provider_id", ForeignKey("providers.id"), primary_key=True),
    Column("location_id", ForeignKey("locations.id"), primary_key=True),
)
provider_os = Table(
    "provider_os", Base.metadata,
    Column("provider_id", ForeignKey("providers.id"), primary_key=True),
    Column("os_id", ForeignKey("os_options.id"), primary_key=True),
)
provider_features = Table(
    "provider_features", Base.metadata,
    Column("provider_id", ForeignKey("providers.id"), primary_key=True),
    Column("feature_id", ForeignKey("features.id"), primary_key=True),
)


class Location(Base):
    __tablename__ = "locations"
    id = Column(Integer, primary_key=True)
    slug = Column(String(80), unique=True, nullable=False)
    name = Column(String(120), nullable=False)          # «Германия»
    name_in = Column(String(120))                       # «в Германии» — для заголовков
    country_code = Column(String(2))
    is_city = Column(Boolean, default=False)
    # Текст для программатик-страницы. Пишется один раз на локацию.
    intro = Column(Text, default="")

    providers = relationship("Provider", secondary=provider_locations,
                            back_populates="locations")


class OSOption(Base):
    __tablename__ = "os_options"
    id = Column(Integer, primary_key=True)
    slug = Column(String(80), unique=True, nullable=False)
    name = Column(String(120), nullable=False)          # «Ubuntu 24.04»
    family = Column(String(40))                         # linux / windows
    intro = Column(Text, default="")

    providers = relationship("Provider", secondary=provider_os,
                            back_populates="os_options")


class Feature(Base):
    __tablename__ = "features"
    id = Column(Integer, primary_key=True)
    slug = Column(String(80), unique=True, nullable=False)
    name = Column(String(120), nullable=False)          # «Бесплатная смена IP»
    intro = Column(Text, default="")

    providers = relationship("Provider", secondary=provider_features,
                            back_populates="features")


class UseCase(Base):
    """Страницы «VPS для X» — Minecraft, Telegram-бот, VPN, Docker, 1С…"""
    __tablename__ = "use_cases"
    id = Column(Integer, primary_key=True)
    slug = Column(String(80), unique=True, nullable=False)
    name = Column(String(120), nullable=False)
    intro = Column(Text, default="")
    # Требования к конфигурации — по ним подбираются тарифы автоматически
    min_ram_gb = Column(Float, default=1)
    min_vcpu = Column(Integer, default=1)
    min_disk_gb = Column(Integer, default=10)


# ─────────────────────────────────────────────────────────────────────────
#  ПРОВАЙДЕР
# ─────────────────────────────────────────────────────────────────────────
class Provider(Base):
    __tablename__ = "providers"
    id = Column(Integer, primary_key=True)
    slug = Column(String(80), unique=True, nullable=False)
    name = Column(String(120), nullable=False)
    aliases = Column(String(255), default="")           # через запятую
    tagline = Column(String(255), default="")
    description = Column(Text, default="")
    website_url = Column(String(255), default="")
    # Партнёрская ссылка. Наружу отдаётся только через /go/{slug}/
    # с rel="sponsored nofollow" — требование Google к платным ссылкам.
    affiliate_url = Column(String(500), default="")
    founded_year = Column(Integer)
    region = Column(String(40), default="")

    # ── РАСКРЫТИЕ АФФИЛИАЦИИ ──────────────────────────────────────────
    # Ключевое условие честности проекта: если провайдер принадлежит
    # владельцу сайта, на карточке и в рейтинге показывается плашка.
    # Балл при этом считается ТОЙ ЖЕ формулой — см. rating.py.
    is_owner_product = Column(Boolean, default=False)

    # ── ИНФРАСТРУКТУРНЫЙ СЛЕД (наш уникальный блок) ────────────────────
    # Источник: collectors/network.py (RIPEstat + PeeringDB).
    # Ни один агрегатор в нише этого не показывает, а покупателю важно:
    # видно, кто владеет сетью, а кто перепродаёт чужую.
    asn = Column(Integer)
    # Держатель автономной системы по реестру RIPE — открытые данные.
    # Показывает юрлицо за брендом: полезно покупателю (видно, кто на самом
    # деле оператор) и делает вердикт о собственности сети проверяемым.
    asn_holder = Column(String(255), default="")
    v4_prefixes = Column(Integer)
    v4_ips = Column(Integer)
    v6_prefixes = Column(Integer)
    ix_count = Column(Integer)          # точек обмена трафиком
    fac_count = Column(Integer)         # дата-центров присутствия
    # Когда след последний раз ПРОВЕРЯЛСЯ. Без этой отметки нельзя отличить
    # «проверили, своей сети нет» от «не проверяли вовсе» — а разница
    # принципиальная: назвать перепродавцом крупную сеть только потому, что
    # её ASN не попал в наш список сбора, значит опубликовать ложь.
    footprint_checked_at = Column(Date)

    # ── ПРОЗРАЧНОСТЬ (чеклист, заполняется вручную) ───────────────────
    has_sla = Column(Boolean, default=False)
    has_status_page = Column(Boolean, default=False)
    has_refund_policy = Column(Boolean, default=False)
    uptime_sla = Column(Float)                          # 99.9
    uptime_sla_source_url = Column(String(500), default="")
    sla_checked_at = Column(Date)

    # ── БАЛЛЫ РЕЙТИНГА (пересчитываются, не правятся руками) ──────────
    score_price = Column(Float)
    score_uptime = Column(Float)
    score_network = Column(Float)
    score_latency = Column(Float)
    score_reviews = Column(Float)
    score_transparency = Column(Float)
    score_total = Column(Float)
    rating_computed_at = Column(DateTime)

    updated_at = Column(DateTime, default=datetime.utcnow)

    plans = relationship("Plan", back_populates="provider",
                        cascade="all, delete-orphan")
    reviews = relationship("Review", back_populates="provider",
                          cascade="all, delete-orphan")
    external_ratings = relationship("ExternalRating", back_populates="provider",
                                    cascade="all, delete-orphan")
    incidents = relationship("Incident", back_populates="provider",
                            cascade="all, delete-orphan")
    promos = relationship("Promo", back_populates="provider",
                         cascade="all, delete-orphan")
    referral_links = relationship("ReferralLink", back_populates="provider",
                                  cascade="all, delete-orphan")
    locations = relationship("Location", secondary=provider_locations,
                            back_populates="providers")
    os_options = relationship("OSOption", secondary=provider_os,
                             back_populates="providers")
    features = relationship("Feature", secondary=provider_features,
                           back_populates="providers")

    # ── Производные величины (не хранятся, считаются на лету) ─────────
    # Заметка о неполноте данных. Показывается плашкой на карточке и в
    # админке. Нужна, чтобы пробел был виден, а не выглядел как факт:
    # пустая цена не должна читаться как «бесплатно», а отсутствие следа —
    # как «ресейл».
    data_note = Column(Text, default="")

    @property
    def owns_network(self) -> bool:
        """Своя сеть определяется по объёму реально анонсируемых адресов.

        Именно по адресам, а не по наличию номера AS: у сетей с несколькими
        автономными системами след приходит агрегированным, без одного номера.
        """
        return (self.v4_ips or 0) > 0

    @property
    def network_state(self) -> str:
        """Три состояния, а не два: own / resale / unknown.

        «Не проверяли» — это НЕ «сети нет». Провайдер может отсутствовать в
        нашем списке сбора по причинам, никак не связанным с его сетью
        (например, он крупный игрок, а список собирался по нашей лиге).
        Смешивать эти два состояния нельзя: получится ложное утверждение
        о компании.
        """
        if self.owns_network:
            return "own"
        if self.footprint_checked_at:
            return "resale"
        return "unknown"

    @property
    def network_verdict(self) -> str:
        state = self.network_state
        if state == "unknown":
            return ("Инфраструктурный след ещё не проверялся — вывода о том, "
                    "своя у провайдера сеть или арендованная, мы не делаем")
        if state == "resale":
            return (f"Проверено {self.footprint_checked_at.strftime('%d.%m.%Y')}: "
                    "своих анонсов IP-адресов не найдено — вероятно, услуга "
                    "оказывается на арендованном железе")
        # Номер автономной системы и держателя публикуем: это открытые данные
        # RIPE, доступные любому без ключей и регистрации. Именно они делают
        # вердикт проверяемым — читатель может сверить наши цифры сам.
        asn_part = f"AS{self.asn}" if self.asn else "несколько AS"
        parts = [asn_part, f"{self.v4_ips:,} IPv4".replace(",", " ")]
        if self.fac_count:
            parts.append(f"{self.fac_count} ЦОД")
        if self.ix_count:
            parts.append(f"{self.ix_count} точек обмена")
        return "Своя сеть: " + ", ".join(parts)

    @property
    def min_price(self):
        prices = [p.price_rub for p in self.plans if p.price_rub]
        return min(prices) if prices else None

    @property
    def published_reviews(self):
        return [r for r in self.reviews if r.status == "published"]

    @property
    def avg_review_score(self):
        rs = [r.rating for r in self.published_reviews]
        return round(sum(rs) / len(rs), 1) if rs else None

    @property
    def external_review_score(self):
        rows = [r for r in self.external_ratings if r.review_count > 0]
        if not rows:
            return None
        return round(sum(r.score * r.review_count for r in rows)
                     / sum(r.review_count for r in rows), 2)

    @property
    def external_review_count(self):
        return sum(r.review_count for r in self.external_ratings)


# ─────────────────────────────────────────────────────────────────────────
#  ТАРИФ + ИСТОРИЯ ЦЕН
# ─────────────────────────────────────────────────────────────────────────
class Plan(Base):
    __tablename__ = "plans"
    id = Column(Integer, primary_key=True)
    provider_id = Column(Integer, ForeignKey("providers.id"), nullable=False)
    name = Column(String(160), nullable=False)
    vcpu = Column(Integer)
    ram_gb = Column(Float)
    disk_gb = Column(Integer)
    disk_type = Column(String(20), default="NVMe")
    traffic_tb = Column(Float)
    # Цена приводится к рублям по курсу на дату сбора (collectors/fx.py).
    # Исходную валюту храним: для зарубежных провайдеров цена курсозависима,
    # и это надо честно показывать на карточке.
    price_rub = Column(Float)
    price_original = Column(Float)
    currency = Column(String(8), default="RUB")
    period = Column(String(16), default="month")
    in_stock = Column(Boolean, default=True)
    url = Column(String(500), default="")
    location_id = Column(Integer, ForeignKey("locations.id"))
    captured_at = Column(Date, default=date.today)

    provider = relationship("Provider", back_populates="plans")
    location = relationship("Location")
    history = relationship("PriceHistory", back_populates="plan",
                          cascade="all, delete-orphan")

    __table_args__ = (UniqueConstraint("provider_id", "name",
                                       name="uq_plan_provider_name"),)

    @property
    def is_fx_dependent(self) -> bool:
        return self.currency != "RUB"

    @property
    def price_change_pct(self):
        """Изменение цены с первого известного замера. Наш моат: его
        нельзя подделать и нельзя быстро догнать — данные копятся сами."""
        if len(self.history) < 2:
            return None
        pts = sorted(self.history, key=lambda h: h.on_date)
        first, last = pts[0].price_rub, pts[-1].price_rub
        if not first:
            return None
        return round((last - first) / first * 100, 1)


class PriceHistory(Base):
    __tablename__ = "price_history"
    id = Column(Integer, primary_key=True)
    plan_id = Column(Integer, ForeignKey("plans.id"), nullable=False)
    price_rub = Column(Float, nullable=False)
    on_date = Column(Date, nullable=False)

    plan = relationship("Plan", back_populates="history")
    __table_args__ = (UniqueConstraint("plan_id", "on_date",
                                       name="uq_history_plan_date"),)


class Incident(Base):
    """Аварии — источник collectors/status.py (RSS статус-страниц).
    Позволяет сравнить обещанный SLA с фактами."""
    __tablename__ = "incidents"
    id = Column(Integer, primary_key=True)
    provider_id = Column(Integer, ForeignKey("providers.id"), nullable=False)
    title = Column(String(400), nullable=False)
    started_at = Column(DateTime)
    severity = Column(String(20), default="minor")      # minor / major / outage
    source_url = Column(String(500), default="")

    provider = relationship("Provider", back_populates="incidents")


class Promo(Base):
    """Акции и промокоды — источник collectors/offers.py и ads.py.
    Закрывает дырку образца: у него на большинстве карточек «промокодов нет»,
    хотя это высокоинтентный запрос."""
    __tablename__ = "promos"
    id = Column(Integer, primary_key=True)
    provider_id = Column(Integer, ForeignKey("providers.id"), nullable=False)
    text = Column(Text, nullable=False)
    code = Column(String(60), default="")
    url = Column(String(500), default="")
    valid_until = Column(Date)
    seen_at = Column(Date, default=date.today)

    provider = relationship("Provider", back_populates="promos")


# ─────────────────────────────────────────────────────────────────────────
#  ОТЗЫВЫ
# ─────────────────────────────────────────────────────────────────────────
class Review(Base):
    """
    Отзывы модерируются по опубликованным правилам. Выборочно удалять негатив
    нельзя — по этому основанию ФАС уже ходит по отзовикам, и это разрушило бы
    доверие к рейтингу. Статусы: pending → published | rejected,
    причина отклонения обязательна.

    152-ФЗ: имя и e-mail — персональные данные. E-mail не публикуется,
    IP хранится в виде хэша.
    """
    __tablename__ = "reviews"
    id = Column(Integer, primary_key=True)
    provider_id = Column(Integer, ForeignKey("providers.id"), nullable=False)
    author = Column(String(120), default="Анонимно")
    email = Column(String(200), default="")             # не публикуется
    rating = Column(Integer, nullable=False)            # 1..5
    text = Column(Text, default="")
    pros = Column(Text, default="")
    cons = Column(Text, default="")
    status = Column(String(20), default="pending")
    reject_reason = Column(String(255), default="")
    ip_hash = Column(String(64), default="")
    source = Column(String(80), default="hostmetrics")
    source_url = Column(String(500), default="")
    external_id = Column(String(160), default="")
    created_at = Column(DateTime, default=datetime.utcnow)

    provider = relationship("Provider", back_populates="reviews")


class ExternalRating(Base):
    """Агрегированный срез внешней площадки без копирования текстов."""
    __tablename__ = "external_ratings"
    id = Column(Integer, primary_key=True)
    provider_id = Column(Integer, ForeignKey("providers.id"), nullable=False)
    source = Column(String(80), nullable=False)
    score = Column(Float, nullable=False)
    review_count = Column(Integer, nullable=False)
    source_url = Column(String(500), nullable=False)
    collected_at = Column(Date, nullable=False)

    provider = relationship("Provider", back_populates="external_ratings")
    __table_args__ = (
        UniqueConstraint("provider_id", "source",
                         name="uq_external_rating_provider_source"),
    )


# ─────────────────────────────────────────────────────────────────────────
#  ГЛОССАРИЙ
# ─────────────────────────────────────────────────────────────────────────
class GlossaryTerm(Base):
    __tablename__ = "glossary_terms"
    id = Column(Integer, primary_key=True)
    slug = Column(String(120), unique=True, nullable=False)
    term = Column(String(160), nullable=False)
    short_def = Column(Text, default="")                # для разметки DefinedTerm
    body = Column(Text, default="")
    updated_at = Column(DateTime, default=datetime.utcnow)


# ─────────────────────────────────────────────────────────────────────────
#  РЕДАКЦИОННЫЙ БЛОГ
# ─────────────────────────────────────────────────────────────────────────
class Article(Base):
    __tablename__ = "articles"
    id = Column(Integer, primary_key=True)
    slug = Column(String(160), unique=True, nullable=False)
    title = Column(String(255), nullable=False)
    summary = Column(Text, default="")
    body = Column(Text, default="")
    category = Column(String(80), default="Разбор")
    read_minutes = Column(Integer, default=5)
    published_at = Column(Date, default=date.today)
    is_published = Column(Boolean, default=True)
    cover_url = Column(String(500), default="")
    seo_title = Column(String(255), default="")
    seo_description = Column(Text, default="")
    updated_at = Column(DateTime, default=datetime.utcnow)


# ─────────────────────────────────────────────────────────────────────────
#  РЕКЛАМА — с маркировкой по требованиям РФ
# ─────────────────────────────────────────────────────────────────────────
class AdSlot(Base):
    """
    Рекламное место. Маркировка встроена в модель, а не прикручена сбоку:
    без пометки «Реклама», токена erid и данных рекламодателя запись нельзя
    опубликовать (проверка в admin.py). Штраф за один непромаркированный
    креатив — 100–500 тыс ₽, поэтому это ограничение на уровне данных.

    Ключевое правило проекта: рекламное место НЕ влияет на балл рейтинга.
    Связи с полями score_* у этой таблицы нет вообще — по построению.
    """
    __tablename__ = "ad_slots"
    id = Column(Integer, primary_key=True)
    position = Column(String(60), nullable=False)   # home_top / provider_side / …
    provider_id = Column(Integer, ForeignKey("providers.id"))
    title = Column(String(255), default="")
    body = Column(Text, default="")
    target_url = Column(String(500), default="")
    creative_url = Column(String(500), default="")
    creative_type = Column(String(30), default="html")
    internal_note = Column(Text, default="")

    # ── обязательная маркировка ───────────────────────────────────────
    erid = Column(String(120), default="")
    advertiser_name = Column(String(255), default="")
    advertiser_inn = Column(String(20), default="")

    active_from = Column(Date)
    active_to = Column(Date)
    alert_days = Column(Integer, default=7)
    is_active = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)

    provider = relationship("Provider")

    @property
    def marking_complete(self) -> bool:
        return bool(self.erid and self.advertiser_name and self.advertiser_inn)

    @property
    def schedule_state(self) -> str:
        today = date.today()
        if not self.is_active:
            return "off"
        if self.active_from and self.active_from > today:
            return "scheduled"
        if self.active_to and self.active_to < today:
            return "expired"
        if (self.active_to and
                (self.active_to - today).days <= (self.alert_days or 7)):
            return "expiring"
        return "active"


class ReferralLink(Base):
    """Управляемая партнёрская ссылка провайдера.

    Период действия и предупреждение хранятся отдельно от рекламы: ссылка
    может быть партнёрской, но не является рекламным баннером и не участвует
    в рейтинге.
    """
    __tablename__ = "referral_links"
    id = Column(Integer, primary_key=True)
    provider_id = Column(Integer, ForeignKey("providers.id"), nullable=False)
    label = Column(String(160), default="Перейти на сайт")
    url = Column(String(700), nullable=False)
    placement = Column(String(60), default="all")
    disclosure = Column(String(255), default="Партнёрская ссылка")
    active_from = Column(Date)
    active_to = Column(Date)
    alert_days = Column(Integer, default=7)
    priority = Column(Integer, default=100)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)

    provider = relationship("Provider", back_populates="referral_links")

    @property
    def schedule_state(self) -> str:
        today = date.today()
        if not self.is_active:
            return "off"
        if self.active_from and self.active_from > today:
            return "scheduled"
        if self.active_to and self.active_to < today:
            return "expired"
        if (self.active_to and
                (self.active_to - today).days <= (self.alert_days or 7)):
            return "expiring"
        return "active"


class SitePage(Base):
    """Редактируемые заголовки и тексты основных публичных страниц."""
    __tablename__ = "site_pages"
    id = Column(Integer, primary_key=True)
    key = Column(String(80), unique=True, nullable=False)
    label = Column(String(160), nullable=False)
    eyebrow = Column(String(255), default="")
    title = Column(String(500), default="")
    subtitle = Column(Text, default="")
    body = Column(Text, default="")
    seo_title = Column(String(255), default="")
    seo_description = Column(Text, default="")
    is_enabled = Column(Boolean, default=True)
    updated_at = Column(DateTime, default=datetime.utcnow)


class Setting(Base):
    """Настройки: веса рейтинга и прочее. Веса лежат в базе, чтобы админка
    могла их менять и чтобы страница «Методология» показывала ровно то, по
    чему реально считается балл."""
    __tablename__ = "settings"
    key = Column(String(80), primary_key=True)
    value = Column(Text, default="")
