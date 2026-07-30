"""
Админка.

Сделана под конкретные задачи проекта, а не «вообще под контент»:
  • провайдеры и тарифы — правка данных, которые не приходят из сборщиков;
  • модерация отзывов — очередь, с обязательной причиной отклонения;
  • рекламные места — публикация невозможна без полной маркировки;
  • веса рейтинга — правятся здесь, и страница «Методология» показывает
    ровно их, без риска расхождения текста с расчётом;
  • пересчёт рейтинга — кнопкой, поверх свежих данных.

Чего в админке нет намеренно: правки балла руками. Такого поля не
существует в модели — иначе весь смысл честного рейтинга теряется.

Доступ: пароль из переменной AGG_ADMIN_PASSWORD (по умолчанию admin).
Для прототипа на localhost этого достаточно; перед выходом в интернет —
заменить на нормальную авторизацию, см. README.
"""
import base64
import hashlib
import hmac
import os
import secrets
import time
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Request, Depends, Form, HTTPException, Cookie
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from db import get_session
from models import (
    Provider, Plan, Review, AdSlot, GlossaryTerm, Location, Article,
    UseCase, SitePage, ReferralLink,
)
from rating import recompute_all, get_weights, save_weights, DEFAULT_WEIGHTS, WEIGHT_LABELS

router = APIRouter(prefix="/admin")
templates = None            # проставляется из app.py

PASSWORD = os.environ.get("AGG_ADMIN_PASSWORD", "admin")
COOKIE = "agg_admin"
COOKIE_TTL = 60 * 60 * 12
COOKIE_SECURE = os.environ.get("AGG_COOKIE_SECURE", "").lower() in ("1", "true", "yes")
SESSION_SECRET = os.environ.get("AGG_SESSION_SECRET") or secrets.token_urlsafe(32)
_login_attempts: dict[str, list[float]] = {}

PAGE_DEFAULTS = {
    "home": {
        "label": "Главная",
        "eyebrow": "HOSTMETRICS",
        "title": "ВЫБЕРИ VPS ПО ДАННЫМ, А НЕ ПО РЕКЛАМЕ",
        "subtitle": "Единая формула · открытые источники · без скрытых поправок",
    },
    "gpu": {
        "label": "GPU-серверы",
        "eyebrow": "Отдельный чарт · отдельные критерии",
        "title": "GPU-СЕРВЕРЫ ДЛЯ ИИ",
        "subtitle": "Сравниваем модель видеокарты, VRAM, тип выделения, оплату и географию",
    },
    "blog": {
        "label": "Блог",
        "title": "Блог о VPS",
        "subtitle": "Объясняем, как сравнивать тарифы, читать SLA и проверять инфраструктуру.",
    },
    "monitoring": {
        "label": "Мониторинг",
        "eyebrow": "Мониторинг локаций",
        "title": "Риски локаций дата-центров",
        "subtitle": "Погодные риски, официальные аварии и состояние инфраструктуры.",
    },
    "methodology": {
        "label": "Методология",
        "title": "Методология рейтинга",
        "subtitle": "Формула, веса и источники данных.",
    },
    "glossary": {
        "label": "Глоссарий",
        "title": "Глоссарий",
        "subtitle": "Термины хостинга простым языком.",
    },
    "about": {
        "label": "О проекте",
        "title": "О проекте",
        "subtitle": "Как устроен рейтинг и на чём зарабатывает проект.",
    },
}

AD_POSITIONS = {
    "home_hero_media": "Главная · видео/HTML в первом экране",
    "home_top_1": "Главная · рекламный слот 01",
    "home_top_2": "Главная · рекламный слот 02",
    "home_top_3": "Главная · рекламный слот 03",
    "blog_top": "Блог · над лентой",
    "article_bottom": "Статья · после текста",
    "provider_side": "Карточка провайдера",
    "gpu_top": "GPU-чарт · над карточками",
}


def _parse_date(value: str) -> date | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _session_token(expires: int) -> str:
    payload = str(expires)
    signature = hmac.new(SESSION_SECRET.encode(), payload.encode(),
                         hashlib.sha256).digest()
    encoded = base64.urlsafe_b64encode(signature).decode().rstrip("=")
    return f"{payload}.{encoded}"


def _valid_session(token: str) -> bool:
    try:
        expires_text, _ = token.split(".", 1)
        expires = int(expires_text)
    except (ValueError, TypeError):
        return False
    if expires < int(time.time()):
        return False
    return hmac.compare_digest(token, _session_token(expires))


def _csrf_token(session_token: str) -> str:
    return hmac.new(SESSION_SECRET.encode(),
                    f"csrf:{session_token}".encode(), hashlib.sha256).hexdigest()


def require_auth(request: Request, agg_admin: str = Cookie(default="")):
    if not _valid_session(agg_admin):
        raise HTTPException(status_code=307, headers={"Location": "/admin/login"})
    request.state.csrf_token = _csrf_token(agg_admin)
    return True


def require_admin_post(request: Request, csrf_token: str = Form(...),
                       agg_admin: str = Cookie(default="")):
    if not _valid_session(agg_admin):
        raise HTTPException(status_code=307, headers={"Location": "/admin/login"})
    if not hmac.compare_digest(csrf_token, _csrf_token(agg_admin)):
        raise HTTPException(status_code=403, detail="Недействительная форма")
    request.state.csrf_token = csrf_token
    return True


@router.get("/articles", response_class=HTMLResponse)
def articles_list(request: Request, _=Depends(require_auth),
                  session: Session = Depends(get_session)):
    return templates.TemplateResponse(request, "admin/articles.html", {
        "articles": session.query(Article)
        .order_by(Article.published_at.desc(), Article.id.desc()).all(),
    })


@router.post("/articles")
def articles_save(_=Depends(require_admin_post),
                  session: Session = Depends(get_session),
                  article_id: int | None = Form(None),
                  slug: str = Form(...), title: str = Form(...),
                  summary: str = Form(""), body: str = Form(""),
                  category: str = Form("Разбор"),
                  read_minutes: int = Form(5),
                  published_at: str = Form(""),
                  cover_url: str = Form(""),
                  seo_title: str = Form(""),
                  seo_description: str = Form(""),
                  is_published: bool = Form(False)):
    article = session.get(Article, article_id) if article_id else None
    if article is None:
        article = Article(slug=slug.strip())
        session.add(article)
    article.slug = slug.strip()
    article.title = title.strip()
    article.summary = summary.strip()
    article.body = body.strip()
    article.category = category.strip() or "Разбор"
    article.read_minutes = max(1, min(read_minutes, 60))
    article.published_at = _parse_date(published_at) or article.published_at or date.today()
    article.cover_url = cover_url.strip()
    article.seo_title = seo_title.strip()
    article.seo_description = seo_description.strip()
    article.is_published = is_published
    article.updated_at = datetime.utcnow()
    session.commit()
    return RedirectResponse("/admin/articles?ok=1", status_code=303)


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return templates.TemplateResponse(request, "admin/login.html", {
        })


@router.post("/login")
def login(request: Request, password: str = Form(...)):
    client = request.client.host if request.client else "unknown"
    now = time.time()
    recent = [t for t in _login_attempts.get(client, []) if now - t < 900]
    _login_attempts[client] = recent
    if len(recent) >= 10:
        return RedirectResponse("/admin/login?e=locked", status_code=303)
    if not hmac.compare_digest(password, PASSWORD):
        recent.append(now)
        return RedirectResponse("/admin/login?e=1", status_code=303)
    _login_attempts.pop(client, None)
    resp = RedirectResponse("/admin/", status_code=303)
    expires = int(now) + COOKIE_TTL
    resp.set_cookie(COOKIE, _session_token(expires), max_age=COOKIE_TTL,
                    httponly=True, secure=COOKIE_SECURE, samesite="strict",
                    path="/admin")
    return resp


@router.get("/logout")
def logout():
    resp = RedirectResponse("/admin/login", status_code=303)
    resp.delete_cookie(COOKIE, path="/admin")
    return resp


# ─────────────────────────────────────────────────────────────────────────
@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, _=Depends(require_auth),
              session: Session = Depends(get_session)):
    pending = (session.query(Review).filter(Review.status == "pending")
               .order_by(Review.created_at.desc()).all())
    # Список задач: где данных не хватает. Пробелы должны быть видны,
    # иначе пустое поле начинает читаться как факт.
    gaps = [p for p in session.query(Provider).all() if p.data_note]
    ads_unmarked = [a for a in session.query(AdSlot).all()
                    if not a.marking_complete]
    ads = session.query(AdSlot).order_by(AdSlot.active_to).all()
    referrals = (session.query(ReferralLink)
                 .order_by(ReferralLink.active_to).all())
    expiring_ads = [a for a in ads if a.schedule_state in {"expiring", "expired"}]
    expiring_referrals = [
        row for row in referrals
        if row.schedule_state in {"expiring", "expired"}
    ]
    return templates.TemplateResponse(request, "admin/dashboard.html", {
        "counts": {
            "providers": session.query(Provider).count(),
            "plans": session.query(Plan).count(),
            "reviews_published": session.query(Review)
                                 .filter(Review.status == "published").count(),
            "reviews_pending": len(pending),
            "terms": session.query(GlossaryTerm).count(),
            "ads": session.query(AdSlot).count(),
            "referrals": len(referrals),
            "pages": session.query(SitePage).count(),
        },
        "pending": pending, "gaps": gaps, "ads_unmarked": ads_unmarked,
        "expiring_ads": expiring_ads,
        "expiring_referrals": expiring_referrals,
        "today": date.today(),
        "default_password": PASSWORD == "admin",
        "ranked": (session.query(Provider)
                   .filter(Provider.score_total.isnot(None))
                   .order_by(Provider.score_total.desc()).all()),
    })


@router.post("/recompute")
def recompute(_=Depends(require_admin_post),
              session: Session = Depends(get_session)):
    recompute_all(session)
    return RedirectResponse("/admin/?ok=recomputed", status_code=303)


# ─────────────────────────────────────────────────────────────────────────
#  Провайдеры
# ─────────────────────────────────────────────────────────────────────────
@router.get("/providers", response_class=HTMLResponse)
def providers_list(request: Request, _=Depends(require_auth),
                   session: Session = Depends(get_session)):
    return templates.TemplateResponse(request, "admin/providers.html", {
        "providers": session.query(Provider).order_by(Provider.name).all(),
    })


@router.get("/providers/{pid}", response_class=HTMLResponse)
def provider_edit(pid: int, request: Request, _=Depends(require_auth),
                  session: Session = Depends(get_session)):
    p = session.get(Provider, pid)
    if not p:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "admin/provider_edit.html", {
        "p": p,
        "plans": sorted(p.plans, key=lambda x: x.price_rub or 1e9),
        "locations": session.query(Location).order_by(Location.name).all(),
    })


@router.post("/providers/{pid}")
def provider_save(pid: int, _=Depends(require_admin_post),
                  session: Session = Depends(get_session),
                  name: str = Form(...), tagline: str = Form(""),
                  description: str = Form(""), website_url: str = Form(""),
                  affiliate_url: str = Form(""), uptime_sla: str = Form(""),
                  data_note: str = Form(""),
                  uptime_sla_source_url: str = Form(""),
                  location_ids: list[int] = Form([]),
                  has_sla: bool = Form(False),
                  has_status_page: bool = Form(False),
                  has_refund_policy: bool = Form(False),
                  is_owner_product: bool = Form(False)):
    p = session.get(Provider, pid)
    if not p:
        raise HTTPException(404)
    p.name, p.tagline, p.description = name, tagline, description
    p.website_url, p.affiliate_url = website_url, affiliate_url
    p.data_note = data_note.strip()
    p.uptime_sla_source_url = uptime_sla_source_url.strip()
    p.locations = (session.query(Location)
                   .filter(Location.id.in_(location_ids)).all()
                   if location_ids else [])
    try:
        p.uptime_sla = float(uptime_sla) if uptime_sla.strip() else None
    except ValueError:
        pass
    p.has_sla, p.has_status_page = has_sla, has_status_page
    p.has_refund_policy, p.is_owner_product = has_refund_policy, is_owner_product
    p.updated_at = datetime.utcnow()
    session.commit()
    # Балл зависит от прозрачности и SLA — пересчитываем сразу, чтобы
    # рейтинг на сайте не расходился с данными.
    recompute_all(session)
    return RedirectResponse(f"/admin/providers/{pid}?ok=1", status_code=303)


@router.post("/providers/{pid}/plans")
def plan_save(pid: int, _=Depends(require_admin_post),
              session: Session = Depends(get_session),
              plan_id: int | None = Form(None),
              name: str = Form(...), vcpu: int | None = Form(None),
              ram_gb: float | None = Form(None),
              disk_gb: int | None = Form(None),
              traffic_tb: float | None = Form(None),
              price_rub: float | None = Form(None),
              currency: str = Form("RUB"), period: str = Form("month"),
              url: str = Form(""), location_id: int | None = Form(None),
              in_stock: bool = Form(False)):
    provider = session.get(Provider, pid)
    if not provider:
        raise HTTPException(404)
    plan = session.get(Plan, plan_id) if plan_id else None
    if plan and plan.provider_id != pid:
        raise HTTPException(400)
    if plan is None:
        plan = Plan(provider_id=pid, name=name.strip())
        session.add(plan)
    plan.name = name.strip()
    plan.vcpu, plan.ram_gb, plan.disk_gb = vcpu, ram_gb, disk_gb
    plan.traffic_tb, plan.price_rub = traffic_tb, price_rub
    plan.currency = (currency or "RUB").upper()[:8]
    plan.period = period or "month"
    plan.url = url.strip()
    plan.location_id = location_id or None
    plan.in_stock = in_stock
    plan.captured_at = date.today()
    session.commit()
    recompute_all(session)
    return RedirectResponse(
        f"/admin/providers/{pid}?ok=plan#plans", status_code=303
    )


@router.post("/providers/{pid}/plans/{plan_id}/toggle")
def plan_toggle(pid: int, plan_id: int, _=Depends(require_admin_post),
                session: Session = Depends(get_session)):
    plan = session.get(Plan, plan_id)
    if not plan or plan.provider_id != pid:
        raise HTTPException(404)
    plan.in_stock = not plan.in_stock
    session.commit()
    recompute_all(session)
    return RedirectResponse(f"/admin/providers/{pid}#plans", status_code=303)


# ─────────────────────────────────────────────────────────────────────────
#  Модерация отзывов
# ─────────────────────────────────────────────────────────────────────────
@router.get("/reviews", response_class=HTMLResponse)
def reviews_list(request: Request, _=Depends(require_auth),
                 status: str = "pending",
                 session: Session = Depends(get_session)):
    rows = (session.query(Review).filter(Review.status == status)
            .order_by(Review.created_at.desc()).all())
    return templates.TemplateResponse(request, "admin/reviews.html", {
        "rows": rows, "status": status,
    })


@router.post("/reviews/{rid}/{action}")
def review_moderate(rid: int, action: str, _=Depends(require_admin_post),
                    reason: str = Form(""),
                    session: Session = Depends(get_session)):
    """Публикация или отклонение.

    Отклонить можно только с указанием причины из опубликованных правил.
    Выборочно убирать негатив нельзя: по этому основанию ФАС уже ходит по
    отзовикам, и на отфильтрованном рейтинге проект теряет смысл.
    """
    r = session.get(Review, rid)
    if not r:
        raise HTTPException(404)
    if action == "publish":
        r.status, r.reject_reason = "published", ""
    elif action == "reject":
        if not reason.strip():
            return RedirectResponse("/admin/reviews?e=need_reason",
                                    status_code=303)
        r.status, r.reject_reason = "rejected", reason[:255]
    else:
        raise HTTPException(400)
    session.commit()
    recompute_all(session)          # отзывы входят в балл
    return RedirectResponse("/admin/reviews", status_code=303)


# ─────────────────────────────────────────────────────────────────────────
#  Реклама — с проверкой маркировки
# ─────────────────────────────────────────────────────────────────────────
@router.get("/ads", response_class=HTMLResponse)
def ads_list(request: Request, _=Depends(require_auth),
             session: Session = Depends(get_session)):
    return templates.TemplateResponse(request, "admin/ads.html", {
        "ads": (session.query(AdSlot)
                .order_by(AdSlot.position, AdSlot.active_from.desc()).all()),
        "providers": session.query(Provider).order_by(Provider.name).all(),
        "positions": AD_POSITIONS,
        "today": date.today(),
    })


@router.post("/ads")
def ads_create(_=Depends(require_admin_post),
               session: Session = Depends(get_session),
               ad_id: int | None = Form(None),
               position: str = Form(...), title: str = Form(""),
               body: str = Form(""), target_url: str = Form(""),
               creative_url: str = Form(""),
               creative_type: str = Form("html"),
               internal_note: str = Form(""),
               erid: str = Form(""), advertiser_name: str = Form(""),
               advertiser_inn: str = Form(""),
               provider_id: int | None = Form(None),
               active_from: str = Form(""), active_to: str = Form(""),
               alert_days: int = Form(7),
               is_active: bool = Form(False)):
    """Создание рекламного места.

    Публикация без полной маркировки (пометка «Реклама» + токен erid +
    наименование и ИНН рекламодателя) блокируется здесь, а не только в
    шаблоне: штраф за один непромаркированный креатив — 100–500 тыс ₽,
    поэтому ограничение стоит на входе данных.
    """
    ad = session.get(AdSlot, ad_id) if ad_id else None
    if ad is None:
        ad = AdSlot(created_at=datetime.utcnow())
        session.add(ad)
    ad.position = position
    ad.title, ad.body = title.strip(), body.strip()
    ad.target_url, ad.creative_url = target_url.strip(), creative_url.strip()
    ad.creative_type = creative_type if creative_type in {"html", "image", "video"} else "html"
    ad.internal_note = internal_note.strip()
    ad.erid = erid.strip()
    ad.advertiser_name = advertiser_name.strip()
    ad.advertiser_inn = advertiser_inn.strip()
    ad.provider_id = provider_id or None
    ad.active_from = _parse_date(active_from)
    ad.active_to = _parse_date(active_to)
    ad.alert_days = max(1, min(alert_days, 90))
    ad.updated_at = datetime.utcnow()
    if ad.active_from and ad.active_to and ad.active_to < ad.active_from:
        return RedirectResponse("/admin/ads?e=dates", status_code=303)
    if is_active and not ad.marking_complete:
        return RedirectResponse("/admin/ads?e=marking", status_code=303)
    ad.is_active = is_active
    session.commit()
    return RedirectResponse("/admin/ads?ok=1", status_code=303)


@router.post("/ads/{aid}/toggle")
def ads_toggle(aid: int, _=Depends(require_admin_post),
               session: Session = Depends(get_session)):
    ad = session.get(AdSlot, aid)
    if not ad:
        raise HTTPException(404)
    if not ad.is_active and not ad.marking_complete:
        return RedirectResponse("/admin/ads?e=marking", status_code=303)
    ad.is_active = not ad.is_active
    session.commit()
    return RedirectResponse("/admin/ads", status_code=303)


# ─────────────────────────────────────────────────────────────────────────
#  Партнёрские ссылки
# ─────────────────────────────────────────────────────────────────────────
@router.get("/referrals", response_class=HTMLResponse)
def referrals_list(request: Request, _=Depends(require_auth),
                   session: Session = Depends(get_session)):
    return templates.TemplateResponse(request, "admin/referrals.html", {
        "rows": (session.query(ReferralLink)
                 .order_by(ReferralLink.provider_id,
                           ReferralLink.priority,
                           ReferralLink.id).all()),
        "providers": session.query(Provider).order_by(Provider.name).all(),
        "today": date.today(),
    })


@router.post("/referrals")
def referral_save(_=Depends(require_admin_post),
                  session: Session = Depends(get_session),
                  referral_id: int | None = Form(None),
                  provider_id: int = Form(...),
                  label: str = Form("Перейти на сайт"),
                  url: str = Form(...), placement: str = Form("all"),
                  disclosure: str = Form("Партнёрская ссылка"),
                  active_from: str = Form(""), active_to: str = Form(""),
                  alert_days: int = Form(7), priority: int = Form(100),
                  is_active: bool = Form(False)):
    provider = session.get(Provider, provider_id)
    if not provider:
        raise HTTPException(404)
    row = session.get(ReferralLink, referral_id) if referral_id else None
    if row is None:
        row = ReferralLink(provider_id=provider_id, created_at=datetime.utcnow())
        session.add(row)
    row.provider_id = provider_id
    row.label = label.strip() or "Перейти на сайт"
    row.url = url.strip()
    row.placement = placement if placement in {
        "all", "provider", "tariff", "gpu"
    } else "all"
    row.disclosure = disclosure.strip() or "Партнёрская ссылка"
    row.active_from = _parse_date(active_from)
    row.active_to = _parse_date(active_to)
    row.alert_days = max(1, min(alert_days, 90))
    row.priority = max(0, min(priority, 9999))
    row.is_active = is_active
    row.updated_at = datetime.utcnow()
    if row.active_from and row.active_to and row.active_to < row.active_from:
        return RedirectResponse("/admin/referrals?e=dates", status_code=303)
    session.commit()
    return RedirectResponse("/admin/referrals?ok=1", status_code=303)


@router.post("/referrals/{rid}/toggle")
def referral_toggle(rid: int, _=Depends(require_admin_post),
                    session: Session = Depends(get_session)):
    row = session.get(ReferralLink, rid)
    if not row:
        raise HTTPException(404)
    row.is_active = not row.is_active
    row.updated_at = datetime.utcnow()
    session.commit()
    return RedirectResponse("/admin/referrals", status_code=303)


# ─────────────────────────────────────────────────────────────────────────
#  Тексты основных страниц и SEO
# ─────────────────────────────────────────────────────────────────────────
@router.get("/pages", response_class=HTMLResponse)
def pages_list(request: Request, _=Depends(require_auth),
               session: Session = Depends(get_session)):
    stored = {row.key: row for row in session.query(SitePage).all()}
    rows = []
    for key, defaults in PAGE_DEFAULTS.items():
        row = stored.get(key)
        rows.append({
            "key": key,
            "label": defaults["label"],
            "eyebrow": row.eyebrow if row else defaults.get("eyebrow", ""),
            "title": row.title if row else defaults.get("title", ""),
            "subtitle": row.subtitle if row else defaults.get("subtitle", ""),
            "body": row.body if row else "",
            "seo_title": row.seo_title if row else "",
            "seo_description": row.seo_description if row else "",
            "is_enabled": row.is_enabled if row else True,
            "updated_at": row.updated_at if row else None,
        })
    return templates.TemplateResponse(request, "admin/pages.html", {
        "rows": rows,
    })


@router.post("/pages/{key}")
def page_save(key: str, _=Depends(require_admin_post),
              session: Session = Depends(get_session),
              eyebrow: str = Form(""), title: str = Form(""),
              subtitle: str = Form(""), body: str = Form(""),
              seo_title: str = Form(""), seo_description: str = Form(""),
              is_enabled: bool = Form(False)):
    defaults = PAGE_DEFAULTS.get(key)
    if not defaults:
        raise HTTPException(404)
    row = session.query(SitePage).filter(SitePage.key == key).first()
    if row is None:
        row = SitePage(key=key, label=defaults["label"])
        session.add(row)
    row.label = defaults["label"]
    row.eyebrow, row.title = eyebrow.strip(), title.strip()
    row.subtitle, row.body = subtitle.strip(), body.strip()
    row.seo_title = seo_title.strip()
    row.seo_description = seo_description.strip()
    row.is_enabled = is_enabled
    row.updated_at = datetime.utcnow()
    session.commit()
    return RedirectResponse(f"/admin/pages?ok={key}#{key}", status_code=303)


# ─────────────────────────────────────────────────────────────────────────
#  Справочники программатик-страниц
# ─────────────────────────────────────────────────────────────────────────
@router.get("/catalog", response_class=HTMLResponse)
def catalog_list(request: Request, _=Depends(require_auth),
                 session: Session = Depends(get_session)):
    return templates.TemplateResponse(request, "admin/catalog.html", {
        "locations": session.query(Location).order_by(Location.name).all(),
        "use_cases": session.query(UseCase).order_by(UseCase.name).all(),
        "terms": session.query(GlossaryTerm).order_by(GlossaryTerm.term).all(),
    })


@router.post("/catalog/location")
def location_save(_=Depends(require_admin_post),
                  session: Session = Depends(get_session),
                  item_id: int | None = Form(None), slug: str = Form(...),
                  name: str = Form(...), name_in: str = Form(""),
                  country_code: str = Form(""), intro: str = Form(""),
                  is_city: bool = Form(False)):
    row = session.get(Location, item_id) if item_id else None
    if row is None:
        row = Location(slug=slug.strip())
        session.add(row)
    row.slug, row.name = slug.strip(), name.strip()
    row.name_in, row.country_code = name_in.strip(), country_code.strip().upper()
    row.intro, row.is_city = intro.strip(), is_city
    session.commit()
    return RedirectResponse("/admin/catalog?ok=location#locations", status_code=303)


@router.post("/catalog/use-case")
def use_case_save(_=Depends(require_admin_post),
                  session: Session = Depends(get_session),
                  item_id: int | None = Form(None), slug: str = Form(...),
                  name: str = Form(...), intro: str = Form(""),
                  min_ram_gb: float = Form(1), min_vcpu: int = Form(1),
                  min_disk_gb: int = Form(10)):
    row = session.get(UseCase, item_id) if item_id else None
    if row is None:
        row = UseCase(slug=slug.strip())
        session.add(row)
    row.slug, row.name, row.intro = slug.strip(), name.strip(), intro.strip()
    row.min_ram_gb = max(0, min_ram_gb)
    row.min_vcpu = max(1, min_vcpu)
    row.min_disk_gb = max(1, min_disk_gb)
    session.commit()
    return RedirectResponse("/admin/catalog?ok=use-case#use-cases", status_code=303)


@router.post("/catalog/glossary")
def glossary_save(_=Depends(require_admin_post),
                  session: Session = Depends(get_session),
                  item_id: int | None = Form(None), slug: str = Form(...),
                  term: str = Form(...), short_def: str = Form(""),
                  body: str = Form("")):
    row = session.get(GlossaryTerm, item_id) if item_id else None
    if row is None:
        row = GlossaryTerm(slug=slug.strip())
        session.add(row)
    row.slug, row.term = slug.strip(), term.strip()
    row.short_def, row.body = short_def.strip(), body.strip()
    row.updated_at = datetime.utcnow()
    session.commit()
    return RedirectResponse("/admin/catalog?ok=glossary#glossary", status_code=303)


# ─────────────────────────────────────────────────────────────────────────
#  Веса рейтинга
# ─────────────────────────────────────────────────────────────────────────
@router.get("/weights", response_class=HTMLResponse)
def weights_form(request: Request, _=Depends(require_auth),
                 session: Session = Depends(get_session)):
    w = get_weights(session)
    return templates.TemplateResponse(request, "admin/weights.html", {
        "rows": [(k, WEIGHT_LABELS[k], w[k]) for k in DEFAULT_WEIGHTS],
        "total": sum(w.values()),
    })


@router.post("/weights")
def weights_save(request: Request, _=Depends(require_admin_post),
                 session: Session = Depends(get_session),
                 price: float = Form(...), uptime: float = Form(...),
                 network: float = Form(...), latency: float = Form(...),
                 reviews: float = Form(...), transparency: float = Form(...)):
    """Смена весов — публичное действие: страница «Методология» сразу
    покажет новые числа, потому что читает их из той же таблицы."""
    save_weights(session, {"price": price, "uptime": uptime,
                           "network": network, "latency": latency,
                           "reviews": reviews, "transparency": transparency})
    recompute_all(session)
    return RedirectResponse("/admin/weights?ok=1", status_code=303)
