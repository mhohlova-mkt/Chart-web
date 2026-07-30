"""Безопасная публичная выборка сигналов риска из последнего снапшота."""
import json
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STATE = REPO / "state"
PUBLIC_FALLBACK = Path(__file__).resolve().parent / "public_data" / "risks.json"

CITY_NAMES = {
    "Frankfurt": "Франкфурт",
    "Amsterdam": "Амстердам",
    "Helsinki": "Хельсинки",
    "Moscow": "Москва",
    "Dallas": "Даллас",
}
RISK_NAMES = {
    "heat": "аномальная жара",
    "frost": "сильный мороз",
    "storm": "ливень или гроза",
    "wind": "штормовой ветер",
}
CITY_LOCATION_SLUGS = {
    "Frankfurt": {"germaniya"},
    "Amsterdam": {"niderlandy"},
    "Helsinki": {"finlyandiya"},
    "Moscow": {"moskva", "rossiya"},
    "Dallas": {"ssha"},
}


def _latest_snapshot():
    for path in reversed(sorted(STATE.glob("snapshot-*.json"))):
        try:
            return path.stem.replace("snapshot-", ""), json.loads(
                path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            continue
    return None, {}


def public_risks(providers=None):
    """Только внешние сигналы; company.*, финансы и выводы LLM не читаются."""
    generated, snapshot = _latest_snapshot()
    if not snapshot and PUBLIC_FALLBACK.exists():
        try:
            return json.loads(PUBLIC_FALLBACK.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    macro = snapshot.get("macro") or {}
    weather = macro.get("dc_weather")
    if not weather:
        weather = []
        for row in macro.get("dc_heat") or []:
            weather.append({
                **row,
                "risks": ["heat"] if row.get("alert") else [],
                "source": "Open-Meteo",
            })

    locations = []
    providers = list(providers or [])
    for row in weather:
        risks = row.get("risks") or []
        slugs = CITY_LOCATION_SLUGS.get(row.get("city"), set())
        affected = sorted(
            provider.name for provider in providers
            if any(location.slug in slugs for location in provider.locations)
        )
        locations.append({
            "city": CITY_NAMES.get(row.get("city"), row.get("city", "—")),
            "city_code": row.get("city", ""),
            "alert": bool(risks),
            "risk_labels": [RISK_NAMES.get(x, x) for x in risks],
            "max_temp": row.get("max5d_c"),
            "min_temp": row.get("min5d_c"),
            "rain": row.get("max_rain_mm"),
            "wind": row.get("max_wind_ms"),
            "source": row.get("source") or "Open-Meteo",
            "affected_providers": affected,
            "risk_text": ", ".join(RISK_NAMES.get(x, x) for x in risks),
        })

    incidents = []
    for row in (snapshot.get("status") or {}).get("incidents") or []:
        title = row.get("title", "")
        lower = title.lower()
        incidents.append({
            "provider": row.get("provider", "—"),
            "region": row.get("region") or "—",
            "title": title,
            "published": row.get("published"),
            "link": row.get("link"),
            "power_related": row.get("category") == "power" or any(
                word in lower for word in (
                "power", "electric", "utility", "энерг", "электр",
            )),
            "source_type": row.get("source_type") or "official_status",
        })

    return {
        "generated": generated,
        "locations": locations,
        "alerts": [row for row in locations if row["alert"]],
        "incidents": incidents,
        # Цена электроэнергии — индикатор нагрузки/себестоимости, не факт
        # отключения. На странице это подписано именно так.
        "energy": macro.get("energy_eur_mwh") or {},
    }
