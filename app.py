"""
Публичная часть агрегатора.

Устройство повторяет вскрытую у образца схему: 4 сущности + классификаторы,
фильтрация на сервере (у них filters.js всего 1.2 КБ — тяжёлый фронтенд не
нужен), программатик-страницы как архивы терминов классификаторов.

Свои дополнения: блок собственности сети, история цен, раскрытие аффилиации,
маркировка рекламы, расшифровка балла на каждой карточке.
"""
from datetime import date, datetime, timedelta
import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, Request, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from db import get_session, init_db
from models import (
    Provider, Plan, Location, OSOption, Feature, UseCase, Review,
    GlossaryTerm, AdSlot, Article, SitePage, ReferralLink,
)
from rating import (
    get_weights, explain, WEIGHT_LABELS, REFERENCE_CONFIG, COMMON_POOL,
)
import admin as admin_module
from catalog import PUBLIC_PROVIDER_NAMES, is_public_provider
from risk_monitor import public_risks
from gpu_catalog import GPU_OFFERS

BASE_DIR = Path(__file__).resolve().parent

SITE_NAME = "HostMetrics"
SITE_TAGLINE = "Сравнение хостинг-провайдеров на измеримых данных"

# Публично проект не привязан ни к одному провайдеру: рейтинг считается одной
# формулой для всех, ручных правок балла в системе нет, реклама на позицию не
# влияет. Именно это и заявляем вместо раскрытия принадлежности.
#
# Обязательным по существу остаётся раскрытие ПАРТНЁРСКИХ ССЫЛОК — оно есть
# в подвале и на странице «О проекте»: это заработок на переходах, и умалчивать
# о нём нельзя.
METHOD_STATEMENT = (
    "Рейтинг считается по опубликованной формуле одинаково для всех "
    "провайдеров каталога. Баллы не правятся вручную, рекламные размещения "
    "на позицию в рейтинге не влияют."
)
REVIEW_SECRET = os.environ.get("AGG_REVIEW_SECRET") or secrets.token_urlsafe(32)
LOCATION_RISK_CITIES = {
    "niderlandy": {"amsterdam", "амстердам"},
    "germaniya": {"frankfurt", "франкфурт"},
    "ssha": {"dallas", "даллас"},
    "finlyandiya": {"helsinki", "хельсинки"},
    "rossiya": {"moscow", "москва", "saint petersburg", "санкт-петербург"},
    "moskva": {"moscow", "москва"},
}

app = FastAPI(title=SITE_NAME, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")

app.include_router(admin_module.router)
admin_module.templates = templates


@app.on_event("startup")
def _startup():
    init_db()


def _fmt_money(v):
    if v is None:
        return "—"
    return f"{v:,.0f} ₽".replace(",", " ")


templates.env.filters["money"] = _fmt_money
templates.env.globals.update(
    SITE_NAME=SITE_NAME, SITE_TAGLINE=SITE_TAGLINE,
    METHOD_STATEMENT=METHOD_STATEMENT, today=date.today(),
)


def _ranked(session: Session):
    return (session.query(Provider)
            .filter(Provider.name.in_(PUBLIC_PROVIDER_NAMES))
            .filter(Provider.score_total.isnot(None))
            .order_by(Provider.score_total.desc()).all())


def _public_providers(session: Session):
    return (session.query(Provider)
            .filter(Provider.name.in_(PUBLIC_PROVIDER_NAMES)).all())


def _plans_for_filters(provider: Provider, location_slug: str = ""):
    """Return actually available plans for the selected location.

    A plan with no location attached is a provider-wide tariff and is available
    in every location only while that provider has no location-specific prices.
    For location-specific grids, an exact location or the same country matches
    (for example, a Moscow tariff also matches the broader “Russia” filter).
    """
    available = [
        plan for plan in provider.plans
        if plan.in_stock and plan.price_rub is not None
    ]
    if not location_slug:
        return available

    selected = next(
        (loc for loc in provider.locations if loc.slug == location_slug), None
    )
    if selected is None:
        return []

    has_specific_prices = any(plan.location is not None for plan in available)
    if not has_specific_prices:
        return available

    return [
        plan for plan in available
        if plan.location is not None
        and (
            plan.location.slug == selected.slug
            or (
                plan.location.country_code
                and plan.location.country_code == selected.country_code
            )
        )
    ]


def _active_ads(session: Session, position: str):
    """Только полностью промаркированные объявления. Без пометки «Реклама»,
    токена erid и данных рекламодателя показывать нельзя — штраф 100–500 тыс ₽
    за один креатив, поэтому фильтр стоит и здесь, и в админке."""
    today = date.today()
    rows = (session.query(AdSlot)
            .filter(AdSlot.position == position, AdSlot.is_active.is_(True))
            .all())
    return [a for a in rows if a.marking_complete
            and (not a.active_from or a.active_from <= today)
            and (not a.active_to or a.active_to >= today)]


def _page_content(session: Session, key: str):
    row = session.query(SitePage).filter(SitePage.key == key).first()
    return row if row and row.is_enabled else None


def _review_token(slug: str, issued: int) -> str:
    signature = hmac.new(REVIEW_SECRET.encode(),
                         f"{slug}:{issued}".encode(), hashlib.sha256).hexdigest()
    return f"{issued}.{signature}"


def _valid_review_token(slug: str, token: str) -> bool:
    try:
        issued_text, _ = token.split(".", 1)
        issued = int(issued_text)
    except (ValueError, TypeError):
        return False
    age = int(time.time()) - issued
    if age < 3 or age > 60 * 60 * 2:
        return False
    return hmac.compare_digest(token, _review_token(slug, issued))


# ─────────────────────────────────────────────────────────────────────────
#  Главная — рейтинг
# ─────────────────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
def home(request: Request, location: str = "", review_score: str = "",
         sort: str = "rating",
         session: Session = Depends(get_session)):
    allowed_review_scores = {"", "3", "4", "4.5"}
    if review_score not in allowed_review_scores:
        review_score = ""
    if sort not in {"rating", "price", "reviews"}:
        sort = "rating"

    all_providers = _ranked(session)
    providers = []
    for provider in all_providers:
        if location and not any(loc.slug == location
                                for loc in provider.locations):
            continue
        matched_plans = _plans_for_filters(provider, location)
        if not matched_plans:
            continue
        filtered_price = min(plan.price_rub for plan in matched_plans)
        # Transient presentation value: the table must show the exact price
        # that passed the active filters, not an unrelated global minimum.
        provider.filtered_min_price = filtered_price
        provider.filtered_plan_count = len(matched_plans)
        providers.append(provider)

    if review_score:
        threshold = float(review_score)
        providers = [
            provider for provider in providers
            if provider.external_review_score is not None
            and provider.external_review_score >= threshold
        ]

    if sort == "price":
        providers.sort(key=lambda p: p.filtered_min_price)
    elif sort == "reviews":
        providers.sort(
            key=lambda p: (
                p.external_review_score is not None,
                p.external_review_score or 0,
                p.external_review_count,
            ),
            reverse=True,
        )

    locations = session.query(Location).order_by(Location.name).all()
    monitor = public_risks(_public_providers(session))
    return templates.TemplateResponse(request, "index.html", {
        "page": _page_content(session, "home"),
        "providers": providers,
        "locations": locations,
        "use_cases": session.query(UseCase).all(),
        "ads_hero_media": _active_ads(session, "home_hero_media"),
        "ads_top_1": _active_ads(session, "home_top_1"),
        "ads_top_2": _active_ads(session, "home_top_2"),
        "ads_top_3": _active_ads(session, "home_top_3"),
        "articles": (session.query(Article)
                     .filter(Article.is_published.is_(True))
                     .order_by(Article.published_at.desc(), Article.id.desc())
                     .limit(3).all()),
        "monitor": monitor,
        "filters": {
            "location": location,
            "review_score": review_score,
            "sort": sort,
            "active": bool(location or review_score or sort != "rating"),
        },
        "stats": {
            "providers": len(_public_providers(session)),
            "plans": sum(len(p.plans) for p in _public_providers(session)),
            "reviews": session.query(Review)
                       .filter(Review.status == "published").count(),
            "terms": session.query(GlossaryTerm).count(),
        },
        "matched_plans": sum(p.filtered_plan_count for p in providers),
    })


# ─────────────────────────────────────────────────────────────────────────
#  Карточка провайдера
# ─────────────────────────────────────────────────────────────────────────
@app.get("/p/{slug}/", response_class=HTMLResponse)
def provider_page(slug: str, request: Request,
                  session: Session = Depends(get_session)):
    p = session.query(Provider).filter(Provider.slug == slug).first()
    if not p or not is_public_provider(p.name):
        raise HTTPException(404)

    ranked = _ranked(session)
    position = next((i for i, x in enumerate(ranked, 1) if x.id == p.id), None)
    plans = sorted([pl for pl in p.plans if pl.price_rub],
                   key=lambda pl: pl.price_rub)
    location_ids = {location.id for location in p.locations}

    def _similarity(other: Provider):
        shared_locations = len(
            location_ids.intersection(location.id for location in other.locations)
        )
        price_delta = abs((other.min_price or 10**9) - (p.min_price or 10**9))
        review_delta = abs(
            (other.external_review_score or 0)
            - (p.external_review_score or 0)
        )
        return (-shared_locations, price_delta, review_delta)

    similar = sorted(
        [x for x in ranked if x.id != p.id], key=_similarity
    )[:4]

    tariff_urls = list(dict.fromkeys(
        plan.url for plan in plans if plan.url
    ))
    tariff_checked = max(
        (plan.captured_at for plan in plans if plan.captured_at),
        default=None,
    )
    data_sources = [{
        "label": "Тарифы и характеристики",
        "status": "официальный сайт",
        "checked_at": tariff_checked,
        "url": tariff_urls[0] if tariff_urls else p.website_url,
    }]
    if p.uptime_sla_source_url:
        data_sources.append({
            "label": "SLA",
            "status": (
                f"{p.uptime_sla}% опубликовано"
                if p.uptime_sla is not None else "документ без общего числа"
            ),
            "checked_at": p.sla_checked_at,
            "url": p.uptime_sla_source_url,
        })
    for rating in p.external_ratings:
        data_sources.append({
            "label": f"Отзывы · {rating.source}",
            "status": f"{rating.score}/5 · {rating.review_count} отзывов",
            "checked_at": rating.collected_at,
            "url": rating.source_url,
        })
    if p.asn:
        data_sources.extend([
            {
                "label": "Маршрутизация и IP",
                "status": f"AS{p.asn}",
                "checked_at": p.footprint_checked_at,
                "url": f"https://stat.ripe.net/AS{p.asn}",
            },
            {
                "label": "ЦОД и точки обмена",
                "status": "PeeringDB",
                "checked_at": p.footprint_checked_at,
                "url": f"https://www.peeringdb.com/net?asn={p.asn}",
            },
        ])

    review_issued = int(time.time())
    return templates.TemplateResponse(request, "provider.html", {
        "p": p, "position": position,
        "total_providers": len(ranked), "plans": plans,
        "breakdown": explain(p, get_weights(session)),
        "reviews": sorted(p.published_reviews,
                          key=lambda r: r.created_at or date.today(),
                          reverse=True),
        "similar": similar,
        "data_sources": data_sources,
        "ads": _active_ads(session, "provider_side"),
        "reference": REFERENCE_CONFIG,
        "review_token": _review_token(slug, review_issued),
        "location_risks": [
            row for row in public_risks([p])["alerts"]
            if p.name in row["affected_providers"]
        ],
    })


# ─────────────────────────────────────────────────────────────────────────
#  Программатик-страницы: архивы классификаторов
# ─────────────────────────────────────────────────────────────────────────
# Механизм, ради которого делался обратный инжиниринг: 167 «SEO-лендингов»
# образца — это не написанные руками страницы, а именно такие архивы.
# Один шаблон + данные дают сотни страниц.

@app.get("/vps/{slug}/", response_class=HTMLResponse)
def location_page(slug: str, request: Request,
                  session: Session = Depends(get_session)):
    loc = session.query(Location).filter(Location.slug == slug).first()
    if not loc:
        raise HTTPException(404)
    provs = []
    plans = []
    for provider in loc.providers:
        if not is_public_provider(provider.name) or provider.score_total is None:
            continue
        matched = _plans_for_filters(provider, slug)
        if not matched:
            continue
        provider.filtered_min_price = min(plan.price_rub for plan in matched)
        provider.filtered_plan_count = len(matched)
        provs.append(provider)
        plans.extend(matched)
    provs.sort(key=lambda x: -(x.score_total or 0))
    plans = sorted(plans, key=lambda pl: pl.price_rub)[:40]
    monitor = public_risks(provs)
    risk_cities = LOCATION_RISK_CITIES.get(slug, {loc.name.lower()})
    location_alerts = [
        alert for alert in monitor["alerts"]
        if any(
            provider.name in alert["affected_providers"]
            for provider in provs
        )
        and any(city in alert["city"].lower() for city in risk_cities)
    ]
    return templates.TemplateResponse(request, "taxonomy.html", {
        "kind": "локация",
        "title": f"VPS {loc.name_in or loc.name}",
        "subtitle": f"Провайдеры с серверами {loc.name_in or loc.name} — "
                    f"сравнение цен и оценок",
        "intro": loc.intro,
        "providers": provs, "plans": plans,
        "location_alerts": location_alerts,
        "location_incidents": monitor["incidents"],
        "siblings": session.query(Location).order_by(Location.name).all(),
        "sibling_base": "/vps",
    })


@app.get("/os/{slug}/", response_class=HTMLResponse)
def os_page(slug: str, request: Request,
            session: Session = Depends(get_session)):
    os_opt = session.query(OSOption).filter(OSOption.slug == slug).first()
    if not os_opt:
        raise HTTPException(404)
    provs = sorted([x for x in os_opt.providers
                    if is_public_provider(x.name) and x.score_total is not None],
                   key=lambda x: -(x.score_total or 0))
    plans = sorted([pl for x in provs for pl in x.plans if pl.price_rub],
                   key=lambda pl: pl.price_rub)[:40]
    return templates.TemplateResponse(request, "taxonomy.html", {
        "kind": "операционная система",
        "title": f"VPS с {os_opt.name}",
        "subtitle": f"Где взять сервер с {os_opt.name} — цены и оценки",
        "intro": os_opt.intro, "providers": provs, "plans": plans,
        "siblings": session.query(OSOption).all(), "sibling_base": "/os",
    })


@app.get("/dlya/{slug}/", response_class=HTMLResponse)
def use_case_page(slug: str, request: Request,
                  session: Session = Depends(get_session)):
    uc = session.query(UseCase).filter(UseCase.slug == slug).first()
    if not uc:
        raise HTTPException(404)
    # Тарифы подбираются по требованиям задачи автоматически — руками
    # эти страницы не наполняются.
    plans = sorted(
        [pl for pl in session.query(Plan).all()
         if pl.price_rub and (pl.ram_gb or 0) >= uc.min_ram_gb
         and (pl.vcpu or 0) >= uc.min_vcpu],
        key=lambda pl: pl.price_rub)[:40]
    prov_ids = {pl.provider_id for pl in plans}
    provs = sorted([x for x in _public_providers(session)
                    if x.id in prov_ids and x.score_total is not None],
                   key=lambda x: -(x.score_total or 0))
    return templates.TemplateResponse(request, "taxonomy.html", {
        "kind": "задача",
        "title": f"VPS для {uc.name}",
        "subtitle": f"Минимум под задачу: {uc.min_vcpu} vCPU, "
                    f"{uc.min_ram_gb:g} ГБ RAM, {uc.min_disk_gb} ГБ диска",
        "intro": uc.intro, "providers": provs, "plans": plans,
        "siblings": session.query(UseCase).all(), "sibling_base": "/dlya",
    })


@app.get("/feature/{slug}/", response_class=HTMLResponse)
def feature_page(slug: str, request: Request,
                 session: Session = Depends(get_session)):
    f = session.query(Feature).filter(Feature.slug == slug).first()
    if not f:
        raise HTTPException(404)
    provs = sorted([x for x in f.providers
                    if is_public_provider(x.name) and x.score_total is not None],
                   key=lambda x: -(x.score_total or 0))
    plans = sorted([pl for x in provs for pl in x.plans if pl.price_rub],
                   key=lambda pl: pl.price_rub)[:40]
    return templates.TemplateResponse(request, "taxonomy.html", {
        "kind": "возможность", "title": f.name,
        "subtitle": f"Провайдеры, у которых есть: {f.name.lower()}",
        "intro": f.intro, "providers": provs, "plans": plans,
        "siblings": session.query(Feature).all(), "sibling_base": "/feature",
    })


# ─────────────────────────────────────────────────────────────────────────
#  Сравнение 2–4 провайдеров
# ─────────────────────────────────────────────────────────────────────────
@app.get("/compare/", response_class=HTMLResponse)
def compare_many(request: Request, session: Session = Depends(get_session)):
    requested = request.query_params.getlist("providers")
    # Сохраняем порядок выбора, удаляем повторы и жёстко ограничиваем экран:
    # больше четырёх колонок перестают быть читаемыми даже на десктопе.
    slugs = list(dict.fromkeys(requested))[:4]
    providers = []
    for slug in slugs:
        provider = session.query(Provider).filter_by(slug=slug).first()
        if provider and is_public_provider(provider.name):
            provider.comparison_tariff_url = next(
                (plan.url for plan in provider.plans if plan.url),
                provider.website_url,
            )
            providers.append(provider)

    ranked = _ranked(session)
    positions = {provider.id: index for index, provider in enumerate(ranked, 1)}
    weights = get_weights(session)
    comparison_rows = []
    if providers:
        breakdowns = [explain(provider, weights) for provider in providers]
        for index, first in enumerate(breakdowns[0]):
            comparison_rows.append({
                "label": first["label"],
                "weight": first["effective_weight"],
                "cells": [rows[index] for rows in breakdowns],
            })

    return templates.TemplateResponse(request, "compare.html", {
        "providers": providers,
        "all_providers": ranked,
        "positions": positions,
        "comparison_rows": comparison_rows,
    })


@app.get("/gpu/", response_class=HTMLResponse)
def gpu_catalog(request: Request, task: str = "", sort: str = "price",
                session: Session = Depends(get_session)):
    allowed_tasks = {"", "inference", "training", "render"}
    if task not in allowed_tasks:
        task = ""
    if sort not in {"price", "vram"}:
        sort = "price"

    offers = [dict(offer) for offer in GPU_OFFERS
              if not task or task in offer["tasks"]]
    providers_by_slug = {
        provider.slug: provider for provider in _public_providers(session)
    }
    for offer in offers:
        offer["catalog_provider"] = providers_by_slug.get(offer["slug"])
    if sort == "vram":
        offers.sort(key=lambda offer: offer["vram_max"], reverse=True)
    else:
        offers.sort(key=lambda offer: (
            offer["price_month"] is None,
            offer["price_month"] or 10**12,
        ))
    return templates.TemplateResponse(request, "gpu.html", {
        "page": _page_content(session, "gpu"),
        "offers": offers,
        "ads": _active_ads(session, "gpu_top"),
        "filters": {"task": task, "sort": sort, "active": bool(task)},
    })


@app.get("/vs/{a}/{b}/", response_class=HTMLResponse)
def compare(a: str, b: str, request: Request,
            session: Session = Depends(get_session)):
    pa = session.query(Provider).filter(Provider.slug == a).first()
    pb = session.query(Provider).filter(Provider.slug == b).first()
    if (not pa or not pb or not is_public_provider(pa.name)
            or not is_public_provider(pb.name)):
        raise HTTPException(404)
    return RedirectResponse(
        f"/compare/?providers={pa.slug}&providers={pb.slug}",
        status_code=301,
    )


# ─────────────────────────────────────────────────────────────────────────
#  Методология, глоссарий, о проекте
# ─────────────────────────────────────────────────────────────────────────
@app.get("/methodology/", response_class=HTMLResponse)
def methodology(request: Request, session: Session = Depends(get_session)):
    """Веса берутся из базы, а не из текста страницы.

    Так исключается расхождение между тем, что написано, и тем, по чему
    реально считается балл. Если веса поменяли в админке — страница
    показывает новые.
    """
    weights = get_weights(session)
    return templates.TemplateResponse(request, "methodology.html", {
        "page": _page_content(session, "methodology"),
        "weights": [(k, WEIGHT_LABELS[k], v) for k, v in weights.items()],
        "common_pool": COMMON_POOL,
        "total": sum(weights[k] for k in COMMON_POOL),
        "reference": REFERENCE_CONFIG,
    })


@app.get("/glossary/", response_class=HTMLResponse)
def glossary(request: Request, session: Session = Depends(get_session)):
    terms = session.query(GlossaryTerm).order_by(GlossaryTerm.term).all()
    return templates.TemplateResponse(request, "glossary.html", {
        "page": _page_content(session, "glossary"),
        "terms": terms})


@app.get("/glossary/{slug}/", response_class=HTMLResponse)
def glossary_term(slug: str, request: Request,
                  session: Session = Depends(get_session)):
    t = session.query(GlossaryTerm).filter(GlossaryTerm.slug == slug).first()
    if not t:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "term.html", {
        "t": t})


@app.get("/about/", response_class=HTMLResponse)
def about(request: Request, session: Session = Depends(get_session)):
    return templates.TemplateResponse(request, "about.html", {
        "page": _page_content(session, "about"),
    })


@app.get("/monitoring/", response_class=HTMLResponse)
def monitoring(request: Request, session: Session = Depends(get_session)):
    """Публичные внешние риски без внутренних данных компаний."""
    return templates.TemplateResponse(request, "monitoring.html", {
        "page": _page_content(session, "monitoring"),
        "monitor": public_risks(_public_providers(session)),
    })


# ─────────────────────────────────────────────────────────────────────────
#  Редакционный блог
# ─────────────────────────────────────────────────────────────────────────
@app.get("/blog/", response_class=HTMLResponse)
def blog(request: Request, session: Session = Depends(get_session)):
    articles = (session.query(Article)
                .filter(Article.is_published.is_(True))
                .order_by(Article.published_at.desc(), Article.id.desc()).all())
    return templates.TemplateResponse(request, "blog.html", {
        "page": _page_content(session, "blog"),
        "articles": articles,
        "ads": _active_ads(session, "blog_top"),
    })


@app.get("/blog/{slug}/", response_class=HTMLResponse)
def article_page(slug: str, request: Request,
                 session: Session = Depends(get_session)):
    article = (session.query(Article)
               .filter_by(slug=slug, is_published=True).first())
    if not article:
        raise HTTPException(404)
    related = (session.query(Article)
               .filter(Article.is_published.is_(True), Article.id != article.id)
               .order_by(Article.published_at.desc()).limit(2).all())
    return templates.TemplateResponse(request, "article.html", {
        "article": article,
        "related": related,
        "ads": _active_ads(session, "article_bottom"),
    })


# ─────────────────────────────────────────────────────────────────────────
#  Отзывы
# ─────────────────────────────────────────────────────────────────────────
@app.post("/review/{slug}/")
def submit_review(slug: str, request: Request, rating: int = Form(...),
                  review_token: str = Form(""), website: str = Form(""),
                  text: str = Form(""),
                  author: str = Form("Анонимно"), pros: str = Form(""),
                  cons: str = Form(""),
                  session: Session = Depends(get_session)):
    """Отзыв уходит в очередь модерации, а не сразу в публикацию.

    E-mail не собираем вовсе — так проще с 152-ФЗ и незачем хранить лишние
    персональные данные.
    """
    p = session.query(Provider).filter(Provider.slug == slug).first()
    if not p or not is_public_provider(p.name):
        raise HTTPException(404)
    # Скрытое поле ловит простых ботов; подписанный токен отсекает отправку
    # формы с другого сайта и слишком быстрые автоматические публикации.
    if website or not _valid_review_token(slug, review_token):
        return RedirectResponse(f"/p/{slug}/?review=invalid#reviews",
                                status_code=303)
    content = " ".join((text, pros, cons)).strip()
    if len(content) < 20:
        return RedirectResponse(f"/p/{slug}/?review=short#reviews",
                                status_code=303)

    client = request.client.host if request.client else "unknown"
    ip_hash = hmac.new(REVIEW_SECRET.encode(), client.encode(),
                       hashlib.sha256).hexdigest()
    cutoff = datetime.utcnow() - timedelta(hours=24)
    recent_count = (session.query(Review)
                    .filter(Review.ip_hash == ip_hash,
                            Review.created_at >= cutoff).count())
    if recent_count >= 3:
        return RedirectResponse(f"/p/{slug}/?review=limit#reviews",
                                status_code=303)
    session.add(Review(provider_id=p.id, author=(author or "Анонимно")[:120],
                       rating=max(1, min(5, rating)), text=text[:4000],
                       pros=pros[:500], cons=cons[:500], status="pending",
                       ip_hash=ip_hash, source="hostmetrics"))
    session.commit()
    return RedirectResponse(f"/p/{slug}/?review=sent", status_code=303)


# ─────────────────────────────────────────────────────────────────────────
#  Партнёрские переходы
# ─────────────────────────────────────────────────────────────────────────
@app.get("/go/{slug}/")
def go(slug: str, session: Session = Depends(get_session)):
    """Партнёрский переход. Закрыт в robots.txt, ссылки помечаются
    rel="sponsored nofollow" — требование Google к платным ссылкам."""
    p = session.query(Provider).filter(Provider.slug == slug).first()
    if not p or not is_public_provider(p.name):
        raise HTTPException(404)
    today = date.today()
    referrals = sorted(
        [
            row for row in p.referral_links
            if row.is_active
            and (not row.active_from or row.active_from <= today)
            and (not row.active_to or row.active_to >= today)
        ],
        key=lambda row: (row.priority, row.id),
    )
    target = (referrals[0].url if referrals
              else p.affiliate_url or p.website_url)
    if not target:
        raise HTTPException(404)
    return RedirectResponse(target, status_code=302)


# ─────────────────────────────────────────────────────────────────────────
#  Служебное для поисковиков и языковых моделей
# ─────────────────────────────────────────────────────────────────────────
@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    # Языковым моделям доступ открыт намеренно: цитируемость в ответах
    # нейросетей — одна из главных целей проекта.
    return (
        "User-agent: *\n"
        "Disallow: /go/\n"
        "Disallow: /admin/\n\n"
        "User-agent: ClaudeBot\nAllow: /\n\n"
        "User-agent: GPTBot\nAllow: /\n\n"
        "User-agent: PerplexityBot\nAllow: /\n\n"
        "User-agent: Google-Extended\nAllow: /\n\n"
        "User-agent: YandexBot\nAllow: /\n\n"
        "Sitemap: /sitemap.xml\n"
    )


@app.get("/llms.txt", response_class=PlainTextResponse)
def llms_txt(session: Session = Depends(get_session)):
    """Файл-указатель для языковых моделей: что за сайт, откуда данные,
    как считается рейтинг. Прямо отвечает на задачу из TZ-GEO —
    цитируемость в ответах нейросетей."""
    ranked = _ranked(session)
    lines = [
        f"# {SITE_NAME}", "",
        f"> {SITE_TAGLINE}", "",
        METHOD_STATEMENT, "",
        "## Методология",
        "Балл считается из данных по опубликованным весам, одинаково для всех "
        "провайдеров. Источники: RIPEstat и PeeringDB (собственность сети), "
        "регулярный сбор цен, RSS статус-страниц (аварии), модерируемые отзывы.",
        "Часть ссылок на провайдеров партнёрские; на балл в рейтинге это "
        "не влияет.",
        f"Актуально на {date.today().isoformat()}.", "",
        "## Рейтинг",
    ]
    for i, p in enumerate(ranked, 1):
        lines.append(f"{i}. {p.name} — {p.score_total}/10 — /p/{p.slug}/")
    lines += ["", "## Разделы", "/gpu/ — GPU-серверы для ИИ",
              "/monitoring/ — риски локаций и аварии",
              "/methodology/ — методология рейтинга",
              "/glossary/ — глоссарий", "/about/ — о проекте"]
    return "\n".join(lines)


@app.get("/sitemap.xml")
def sitemap(session: Session = Depends(get_session)):
    urls = ["/", "/gpu/", "/compare/", "/monitoring/", "/methodology/",
            "/glossary/", "/about/", "/blog/"]
    urls += [f"/p/{p.slug}/" for p in _public_providers(session)]
    urls += [f"/vps/{l.slug}/" for l in session.query(Location).all()]
    urls += [f"/os/{o.slug}/" for o in session.query(OSOption).all()]
    urls += [f"/dlya/{u.slug}/" for u in session.query(UseCase).all()]
    urls += [f"/feature/{f.slug}/" for f in session.query(Feature).all()]
    urls += [f"/glossary/{t.slug}/" for t in session.query(GlossaryTerm).all()]
    urls += [f"/blog/{a.slug}/" for a in session.query(Article)
             .filter(Article.is_published.is_(True)).all()]
    body = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
    return HTMLResponse(
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f'{body}</urlset>',
        media_type="application/xml")
