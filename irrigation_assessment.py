"""FAO-56 style crop water / rainfall / soil-moisture irrigation assessment.

Separate from the climate-hazard decision engine. Implements the authentic-source
balance: ETc − effective rainfall − usable stored soil water → unmet demand →
irrigation threshold (RAW) → estimated additional irrigation.

Forecast soil moisture is never treated as a perfect field measurement.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import yaml

from fetch_live import _config, _get_json, _meteo_hosts, _round, _safe

ROOT = Path(__file__).resolve().parent
CROPS_PATH = ROOT / "irrigation_crops.yaml"


def load_library(path: Path | None = None) -> dict:
    with (path or CROPS_PATH).open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict) or "crops" not in data:
        raise RuntimeError("irrigation_crops.yaml is missing or invalid.")
    return data


def bootstrap_payload(library: dict | None = None) -> dict:
    lib = library or load_library()
    crops = []
    for crop_id, cfg in lib["crops"].items():
        phases = sorted({str(p) for p in (cfg.get("phase_map") or {})} | set(cfg.get("sensitive_phases") or []))
        crops.append({
            "id": crop_id,
            "label": cfg.get("label") or crop_id,
            "seasonal_etc_mm": cfg.get("seasonal_etc_mm"),
            "evidence": cfg.get("evidence") or "",
            "priority_note": cfg.get("priority_note") or "",
            "phases": phases,
            "sensitive_phases": list(cfg.get("sensitive_phases") or []),
            "flooded": bool(cfg.get("flooded")),
        })
    soils = [
        {"id": soil_id, "label": cfg.get("label") or soil_id}
        for soil_id, cfg in (lib.get("soils") or {}).items()
    ]
    return {
        "crops": crops,
        "soils": soils,
        "default_application_efficiency": lib.get("default_application_efficiency", 0.70),
        "forecast_soil_confidence": lib.get("forecast_soil_confidence", 0.70),
        "method": (
            "ETc = Kc × ETo. Net unmet ≈ ETc − effective rainfall − usable stored soil water. "
            "Irrigate before root-zone depletion exceeds RAW = p × TAW. "
            "Forecast soil moisture is discounted and labelled; it is not a field measurement. "
            "Solar and UV are forecast context; ETo already includes solar, and UV is not in unmet demand."
        ),
        "source": lib.get("source") or "FAO-56",
    }


@dataclass
class FieldParams:
    crop_id: str
    phase: str
    soil_id: str
    application_efficiency: float
    measured_available_fraction: float | None
    soil_moisture_source: str  # "measured" | "forecast"


def assess_irrigation(body: dict, library: dict | None = None) -> dict:
    lib = library or load_library()
    crop_id = str(body.get("crop_id") or "").strip().lower()
    if crop_id not in lib["crops"]:
        raise KeyError(f"Unknown crop: {crop_id}")
    crop = lib["crops"][crop_id]
    phase = str(body.get("phase") or "vegetative").strip().lower().replace(" ", "_").replace("-", "_")
    soil_id = str(body.get("soil_id") or "loam").strip().lower()
    if soil_id not in lib["soils"]:
        raise KeyError(f"Unknown soil: {soil_id}")
    soil = lib["soils"][soil_id]

    efficiency = float(body.get("application_efficiency") or lib.get("default_application_efficiency") or 0.70)
    efficiency = min(0.95, max(0.30, efficiency))
    forecast_confidence = float(lib.get("forecast_soil_confidence") or 0.70)

    measured = body.get("measured_available_water_fraction")
    if measured is not None and measured != "":
        measured_frac = min(1.0, max(0.0, float(measured)))
        moisture_source = "measured"
    else:
        measured_frac = None
        moisture_source = "forecast"

    days = body.get("days")
    notes: list[str] = []
    phase_map = crop.get("phase_map") or {}
    if phase not in phase_map:
        notes.append(
            f"Phase '{phase}' is not in the FAO stage map for this crop, so the mid-season Kc was used. "
            "Pick a listed growth stage for a stage-specific coefficient."
        )
    if not isinstance(days, list) or not days:
        if body.get("latitude") in (None, "") or body.get("longitude") in (None, ""):
            raise ValueError("Enter a latitude and a longitude, or supply forecast days.")
        lat = float(body["latitude"])
        lon = float(body["longitude"])
        fetched = fetch_irrigation_forecast(lat, lon)
        days = fetched["days"]
        notes.extend(fetched.get("notes") or [])
    else:
        days = [day for day in days if isinstance(day, dict)][:14]

    params = FieldParams(
        crop_id=crop_id,
        phase=phase,
        soil_id=soil_id,
        application_efficiency=efficiency,
        measured_available_fraction=measured_frac,
        soil_moisture_source=moisture_source,
    )
    return _run_balance(crop, soil, params, days, forecast_confidence, notes)


def fetch_irrigation_forecast(latitude: float, longitude: float) -> dict:
    """Fourteen daily rows: rain, FAO ET0, solar, UV, and root-zone soil moisture."""
    lat = float(latitude)
    lon = float(longitude)
    if not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError("Latitude must be between -90 and 90, and longitude between -180 and 180.")

    key = str(_config().get("open_meteo_api_key") or "").strip()
    hosts = _meteo_hosts(
        "https://customer-api.open-meteo.com/v1/forecast",
        "https://api.open-meteo.com/v1/forecast",
        key,
    )
    # Solar and UV are fetched for context. FAO ET0 already embeds solar radiation
    # in the Penman–Monteith calculation; UV is not used in the water-balance math.
    params = {
        "latitude": f"{lat:.6f}",
        "longitude": f"{lon:.6f}",
        "timezone": "auto",
        "forecast_days": 14,
        "past_days": 0,
        "daily": (
            "precipitation_sum,et0_fao_evapotranspiration,"
            "shortwave_radiation_sum,uv_index_max"
        ),
        "hourly": "soil_moisture_0_to_7cm,soil_moisture_7_to_28cm",
    }
    if key:
        params["apikey"] = key
    errors: list[str] = []
    payload = None
    for host in hosts:
        query = dict(params)
        if "customer-" not in host:
            query.pop("apikey", None)
        try:
            payload = _get_json(host + "?" + urlencode(query), timeout=25)
            if payload.get("error"):
                raise RuntimeError(str(payload.get("reason") or payload)[:240])
            break
        except Exception as exc:
            errors.append(_safe(exc))
            payload = None
    if payload is None:
        raise RuntimeError("Open-Meteo irrigation forecast failed: " + (errors[-1] if errors else "unknown"))

    daily = payload.get("daily") or {}
    hourly = payload.get("hourly") or {}
    dates = daily.get("time") or []
    precip = daily.get("precipitation_sum") or []
    et0 = daily.get("et0_fao_evapotranspiration") or []
    solar = daily.get("shortwave_radiation_sum") or []
    uv = daily.get("uv_index_max") or []
    times = hourly.get("time") or []
    sm_shallow = hourly.get("soil_moisture_0_to_7cm") or []
    sm_mid = hourly.get("soil_moisture_7_to_28cm") or []

    by_date: dict[str, list[int]] = {}
    for index, stamp in enumerate(times):
        by_date.setdefault(str(stamp)[:10], []).append(index)

    days = []
    for i, date in enumerate(dates[:14]):
        indexes = by_date.get(str(date), [])
        shallow = [float(sm_shallow[j]) for j in indexes if j < len(sm_shallow) and sm_shallow[j] is not None]
        mid = [float(sm_mid[j]) for j in indexes if j < len(sm_mid) and sm_mid[j] is not None]
        # Weight toward the deeper band when both exist (better root-zone proxy).
        if shallow and mid:
            theta = 0.35 * (sum(shallow) / len(shallow)) + 0.65 * (sum(mid) / len(mid))
        elif mid:
            theta = sum(mid) / len(mid)
        elif shallow:
            theta = sum(shallow) / len(shallow)
        else:
            theta = None
        days.append({
            "date": str(date),
            "rain_mm": _round(precip[i] if i < len(precip) else None, 2),
            "et0_mm": _round(et0[i] if i < len(et0) else None, 2),
            "solar_mj_m2_day": _round(solar[i] if i < len(solar) else None, 2),
            "uv_index_max": _round(uv[i] if i < len(uv) else None, 1),
            "soil_moisture_m3m3": _round(theta, 3),
            "soil_moisture_source": "forecast",
        })

    notes = [
        "Fourteen-day rain, FAO ET0, solar, UV and soil-moisture forecast from Open-Meteo.",
        "Soil moisture here is a forecast product, not a field probe reading.",
        "Solar radiation is shown for context; crop demand still uses FAO ET0 (which already includes solar). "
        "UV index is not used in the unmet-demand or irrigation-depth calculation.",
    ]
    return {"days": days, "notes": notes}


def _kc_for_phase(crop: dict, phase: str) -> tuple[float, str, float]:
    """Return (Kc, kc_stage, root_depth_m)."""
    phase_map = crop.get("phase_map") or {}
    stage = str(phase_map.get(phase) or "mid")
    kc_block = crop.get("kc") or {}
    if stage == "ini":
        kc = float(kc_block.get("ini") or 0.4)
    elif stage == "late":
        kc = float(kc_block.get("end") or kc_block.get("late") or 0.5)
    else:
        kc = float(kc_block.get("mid") or 1.0)
    roots = crop.get("root_depth_m") or {}
    if stage == "ini":
        zr = float(roots.get("ini") or 0.3)
    elif stage == "late":
        zr = float(roots.get("late") or roots.get("mid") or 1.0)
    else:
        zr = float(roots.get("mid") or 1.0)
    return kc, stage, zr


def _taw_mm(soil: dict, zr_m: float) -> float:
    fc = float(soil["field_capacity"])
    wp = float(soil["wilting_point"])
    return max(1.0, 1000.0 * (fc - wp) * zr_m)


def _effective_rainfall(rain_mm: float, remaining_storage_mm: float) -> float:
    """Portion of rain retained in the root zone (simple FAO-style daily screen)."""
    rain = max(0.0, float(rain_mm))
    if rain <= 0:
        return 0.0
    # Light interception / canopy loss ~1 mm; heavy rain loses more to runoff.
    if rain <= 5:
        retained = max(0.0, rain - 0.5)
    elif rain <= 20:
        retained = 0.8 * rain
    else:
        retained = 0.65 * rain
    return min(retained, max(0.0, remaining_storage_mm))


def _available_fraction_from_theta(theta: float | None, soil: dict) -> float | None:
    if theta is None:
        return None
    fc = float(soil["field_capacity"])
    wp = float(soil["wilting_point"])
    if fc <= wp:
        return None
    return min(1.0, max(0.0, (float(theta) - wp) / (fc - wp)))


def _run_balance(
    crop: dict,
    soil: dict,
    params: FieldParams,
    days: list[dict],
    forecast_confidence: float,
    notes: list[str],
) -> dict:
    kc, kc_stage, zr = _kc_for_phase(crop, params.phase)
    taw = _taw_mm(soil, zr)
    p = float(crop.get("depletion_fraction_p") or 0.5)
    raw = p * taw
    sensitive = params.phase in set(crop.get("sensitive_phases") or [])

    # Starting depletion from measured fraction or first-day forecast moisture.
    if params.measured_available_fraction is not None:
        start_frac = params.measured_available_fraction
        moisture_source = "measured"
        notes.append("Starting soil water uses a field-measured available-water fraction.")
    else:
        first_theta = days[0].get("soil_moisture_m3m3") if days else None
        start_frac = _available_fraction_from_theta(first_theta, soil)
        moisture_source = "forecast"
        if start_frac is None:
            start_frac = 0.70
            notes.append("No usable soil moisture was available; starting available water was assumed at 0.70 of TAW.")
        else:
            notes.append(
                f"Starting soil water uses the forecast root-zone moisture, discounted to "
                f"{int(forecast_confidence * 100)}% confidence so it is not treated as a probe reading."
            )
        # Discount forecast usable water toward drier (safer for irrigation planning).
        start_frac = start_frac * forecast_confidence

    depletion = max(0.0, min(taw, (1.0 - start_frac) * taw))
    rows: list[dict] = []
    alerts: list[dict] = []

    et0_gaps = 0
    for day in days:
        date = str(day.get("date") or "")
        et0_raw = day.get("et0_mm")
        if et0_raw is None or et0_raw == "":
            et0 = 0.0
            et0_gaps += 1
        else:
            et0 = float(et0_raw)
        rain = float(day.get("rain_mm") or 0.0)
        etc = kc * et0
        remaining_to_fc = max(0.0, taw - depletion)
        pe = _effective_rainfall(rain, remaining_to_fc)

        # Keep one running FAO-56 depletion balance. Do not also subtract a second
        # forecast storage term each day (that double-counts soil water).
        day_source = moisture_source
        day_theta = day.get("soil_moisture_m3m3")
        usable_storage = 0.0

        # Standard FAO daily balance update before any recommended irrigation.
        depletion = min(taw, max(0.0, depletion + etc - pe))
        unmet = max(0.0, etc - pe)
        ratio = depletion / raw if raw > 0 else 0.0

        alert = _day_alert(
            depletion=depletion,
            raw=raw,
            taw=taw,
            unmet=unmet,
            pe=pe,
            etc=etc,
            rain=rain,
            sensitive=sensitive,
            flooded=bool(crop.get("flooded")),
            moisture_source=day_source,
            ratio=ratio,
        )
        if et0_raw is None or et0_raw == "":
            alert = dict(alert)
            alert["title"] = "ET0 missing"
            alert["detail"] = (
                (alert.get("detail") or "")
                + " FAO reference ET0 was missing for this day, so crop water use was treated as zero."
            ).strip()
            alert["level"] = "MONITOR" if alert.get("level") == "NORMAL" else alert.get("level")
        net_irrigation = 0.0
        gross_irrigation = 0.0
        depletion_before = depletion
        if alert["recommend_irrigation"]:
            # FAO-56 common practice: when RAW is reached, refill to field capacity.
            net_irrigation = depletion
            gross_irrigation = net_irrigation / params.application_efficiency
            depletion = 0.0

        volume_m3_ha = gross_irrigation * 10.0  # 1 mm over 1 ha = 10 m³
        row = {
            "date": date,
            "et0_mm": round(et0, 2),
            "kc": round(kc, 2),
            "etc_mm": round(etc, 2),
            "rain_mm": round(rain, 2),
            "effective_rain_mm": round(pe, 2),
            "solar_mj_m2_day": _round(day.get("solar_mj_m2_day"), 2),
            "uv_index_max": _round(day.get("uv_index_max"), 1),
            "usable_storage_mm": round(usable_storage, 2),
            "unmet_demand_mm": round(unmet, 2),
            "depletion_mm": round(depletion_before, 2),
            "depletion_after_mm": round(depletion, 2),
            "raw_mm": round(raw, 2),
            "taw_mm": round(taw, 2),
            "depletion_to_raw_ratio": round(ratio, 2),
            "soil_moisture_m3m3": day_theta,
            "soil_moisture_source": day_source,
            "net_irrigation_mm": round(net_irrigation, 1),
            "gross_irrigation_mm": round(gross_irrigation, 1),
            "gross_volume_m3_per_ha": round(volume_m3_ha, 0),
            "alert": alert,
        }
        rows.append(row)
        if alert["level"] != "NORMAL":
            alerts.append({"date": date, **alert})

    if et0_gaps:
        notes.append(
            f"FAO ET0 was missing on {et0_gaps} day(s). Those days used ETc = 0 and must not be treated as zero demand."
        )

    controlling = _controlling_alert(rows)
    return {
        "crop_id": params.crop_id,
        "crop_label": crop.get("label") or params.crop_id,
        "phase": params.phase,
        "kc_stage": kc_stage,
        "kc": round(kc, 2),
        "soil_id": params.soil_id,
        "soil_label": soil.get("label") or params.soil_id,
        "root_depth_m": round(zr, 2),
        "taw_mm": round(taw, 1),
        "raw_mm": round(raw, 1),
        "depletion_fraction_p": p,
        "application_efficiency": params.application_efficiency,
        "soil_moisture_source": moisture_source,
        "forecast_soil_confidence": forecast_confidence if moisture_source == "forecast" else 1.0,
        "sensitive_phase": sensitive,
        "priority_note": crop.get("priority_note") or "",
        "evidence": crop.get("evidence") or "",
        "seasonal_etc_mm": crop.get("seasonal_etc_mm"),
        "method_note": (
            "Net unmet demand ≈ ETc − effective rainfall − usable stored soil water. "
            "Irrigate before depletion exceeds RAW = p × TAW. Gross irrigation = net / application efficiency. "
            "ETc = Kc × ET0; FAO ET0 already includes solar radiation. "
            "Daily solar and UV are shown for context and are not extra terms in unmet demand."
        ),
        "forecast_disclaimer": (
            "A soil-moisture forecast is not interchangeable with a measured soil-moisture value. "
            "Forecast values are discounted and labelled; verify with a field reading when decisions are costly."
            if moisture_source == "forecast"
            else "Starting soil water is based on a measured available-water fraction."
        ),
        "rice_note": (
            "Paddy systems may need extra water for ponding, seepage and percolation beyond this ETc balance."
            if crop.get("flooded")
            else None
        ),
        "days": rows,
        "alerts": alerts,
        "summary": controlling,
        "notes": notes,
    }


def _day_alert(
    *,
    depletion: float,
    raw: float,
    taw: float,
    unmet: float,
    pe: float,
    etc: float,
    rain: float,
    sensitive: bool,
    flooded: bool,
    moisture_source: str,
    ratio: float,
) -> dict:
    source_tag = "forecast soil moisture" if moisture_source == "forecast" else "measured soil moisture"

    # Excess / pause irrigation
    if depletion <= 0.15 * raw and rain >= max(8.0, etc):
        return {
            "level": "EXCESS",
            "title": "Pause irrigation — wet spell",
            "message": (
                f"Root zone is near field capacity with {rain:.1f} mm rain against {etc:.1f} mm ETc. "
                f"Postpone irrigation; check drainage. Based on {source_tag}."
            ),
            "recommend_irrigation": False,
        }
    if depletion <= 0.25 * raw and pe >= etc and rain >= 5:
        return {
            "level": "MONITOR",
            "title": "Rain covers demand",
            "message": (
                f"Effective rain ({pe:.1f} mm) meets or exceeds ETc ({etc:.1f} mm). "
                f"Usually no irrigation if depletion stays below RAW. Based on {source_tag}."
            ),
            "recommend_irrigation": False,
        }

    if ratio >= 1.15 and sensitive:
        return {
            "level": "CRITICAL",
            "title": "Critical deficit in a sensitive stage",
            "message": (
                f"Depletion {depletion:.0f} mm exceeds RAW {raw:.0f} mm during a yield-sensitive phase. "
                f"Unmet demand ≈ {unmet:.1f} mm. Prioritise irrigation if supply and drainage allow. "
                f"Based on {source_tag}."
            ),
            "recommend_irrigation": True,
        }
    if ratio >= 1.0 or (unmet >= 4 and ratio >= 0.85):
        return {
            "level": "IRRIGATE",
            "title": "Schedule irrigation",
            "message": (
                f"Root-zone depletion ({depletion:.0f} mm) has reached or passed RAW ({raw:.0f} mm). "
                f"Estimated unmet net demand ≈ {unmet:.1f} mm. Based on {source_tag}."
            ),
            "recommend_irrigation": True,
        }
    if ratio >= 0.70 or (sensitive and unmet >= 2.5 and ratio >= 0.55):
        return {
            "level": "PREPARE",
            "title": "Prepare to irrigate",
            "message": (
                f"Depletion is {int(ratio * 100)}% of RAW"
                + (" during a sensitive stage" if sensitive else "")
                + f". Unmet demand ≈ {unmet:.1f} mm. Recheck forecast and field moisture. Based on {source_tag}."
            ),
            "recommend_irrigation": unmet >= 3,
        }
    if unmet >= 2 or ratio >= 0.45:
        return {
            "level": "MONITOR",
            "title": "Monitor soil water",
            "message": (
                f"Slight deficit building (depletion {depletion:.0f} mm of RAW {raw:.0f} mm). "
                f"Do not irrigate from rainfall anomaly alone. Based on {source_tag}."
            ),
            "recommend_irrigation": False,
        }
    if flooded and rain >= 15:
        return {
            "level": "MONITOR",
            "title": "Paddy water depth check",
            "message": (
                "Significant rain on a flooded system — manage ponding depth and drainage; "
                "ETc−rain alone can understate field water delivery needs."
            ),
            "recommend_irrigation": False,
        }
    return {
        "level": "NORMAL",
        "title": "Within RAW",
        "message": f"Depletion stays below the irrigation trigger. Based on {source_tag}.",
        "recommend_irrigation": False,
    }


def _controlling_alert(rows: list[dict]) -> dict:
    rank = {"CRITICAL": 5, "IRRIGATE": 4, "EXCESS": 3, "PREPARE": 2, "MONITOR": 1, "NORMAL": 0}
    best = None
    for row in rows:
        alert = row.get("alert") or {}
        score = rank.get(alert.get("level"), 0)
        if best is None or score > best["score"]:
            best = {
                "score": score,
                "level": alert.get("level") or "NORMAL",
                "title": alert.get("title") or "Within RAW",
                "message": alert.get("message") or "",
                "date": row.get("date"),
                "recommend_irrigation": bool(alert.get("recommend_irrigation")),
                "net_irrigation_mm": row.get("net_irrigation_mm"),
                "gross_irrigation_mm": row.get("gross_irrigation_mm"),
                "gross_volume_m3_per_ha": row.get("gross_volume_m3_per_ha"),
            }
    if best is None:
        return {
            "level": "NORMAL",
            "title": "No forecast days",
            "message": "No irrigation forecast days were available.",
            "recommend_irrigation": False,
        }
    best.pop("score", None)
    irrigate_days = [row["date"] for row in rows if (row.get("alert") or {}).get("recommend_irrigation")]
    best["irrigation_days"] = irrigate_days
    best["total_gross_irrigation_mm"] = round(
        sum(float(row.get("gross_irrigation_mm") or 0) for row in rows if (row.get("alert") or {}).get("recommend_irrigation")),
        1,
    )
    return best


def save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
