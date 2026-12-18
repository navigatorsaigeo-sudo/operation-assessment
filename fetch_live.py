"""Fill dashboard weather fields from Open-Meteo and Earth Engine."""

from __future__ import annotations

import calendar
import json
import math
import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "fetch_config.json"
ENV_PATH = ROOT / ".env"

_EE = None
_ENV_LOADED = False
# Cache SPI/SPEI by ~11 km cell for the process lifetime.
_DROUGHT_CACHE: dict[tuple[float, float], dict] = {}
_DROUGHT_FUTURES: dict[tuple[float, float], object] = {}
_DROUGHT_EXECUTOR = ThreadPoolExecutor(max_workers=2)


def load_env(path: Path | None = None) -> None:
    """Load KEY=VALUE pairs from .env into os.environ without overwriting existing vars."""
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    env_file = path or ENV_PATH
    _ENV_LOADED = True
    if not env_file.is_file():
        return
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        os.environ[key] = value


load_env()


def fetch_conditions(latitude: float, longitude: float) -> dict:
    lat = float(latitude)
    lon = float(longitude)
    if not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError("Latitude must be between -90 and 90, and longitude between -180 and 180.")

    weather_notes: list[str] = []
    drought_notes: list[str] = []
    values: dict = {}
    days: list[dict] = []
    weather_error: Exception | None = None
    has_gee = _service_account() is not None

    # Weather returns immediately. SPI/SPEI normally start in the background and
    # are filled via /api/fetch/drought. On serverless (Vercel) the background job
    # cannot outlive the request, so drought is computed synchronously there.
    sync_drought = bool(os.environ.get("VERCEL")) or os.environ.get("GEE_SYNC_DROUGHT", "").strip() in {"1", "true", "yes"}
    try:
        weather, days = _open_meteo(lat, lon, weather_notes)
        values.update(weather)
    except Exception as exc:
        weather_error = exc
        weather_notes.append(f"Open-Meteo did not return weather ({_safe(exc)}).")

    drought_status = "unavailable"
    if has_gee and sync_drought:
        drought = fetch_drought_indexes(lat, lon, wait_seconds=45.0)
        values.update(drought.get("values") or {})
        if drought.get("note"):
            drought_notes.append(drought["note"])
        drought_status = drought.get("status") or "ready"
    elif has_gee:
        drought_status = start_drought_fetch(lat, lon)
        cached = get_drought_cache(lat, lon)
        if cached is not None:
            values.update(cached["values"])
            drought_notes.extend(cached["notes"])
            drought_status = "ready"
        elif drought_status == "pending":
            drought_notes.append(
                "SPI and SPEI are loading in the background and will fill automatically in a few seconds."
            )
    else:
        drought_notes.append(
            "SPI and SPEI were left blank. Set GEE_SERVICE_ACCOUNT_JSON or gee_service_account in fetch_config.json."
        )

    notes = weather_notes + drought_notes
    for day in days:
        if values.get("spi") is not None:
            day["spi"] = values["spi"]
        if values.get("spei") is not None:
            day["spei"] = values["spei"]
    if days:
        notes.append(
            "Fifteen forecast days are ready. SPI and SPEI are the latest monthly indexes and stay the same on each day."
        )
    if not values:
        raise RuntimeError(" ".join(notes) or "No weather values were returned.") from weather_error
    return {
        "values": values,
        "note": " ".join(notes),
        "days": days,
        "drought_status": drought_status,
        "drought_pending": drought_status == "pending",
    }


def get_drought_cache(latitude: float, longitude: float) -> dict | None:
    return _DROUGHT_CACHE.get(_drought_cache_key(float(latitude), float(longitude)))


def start_drought_fetch(latitude: float, longitude: float) -> str:
    """Start Earth Engine SPI/SPEI in the background. Returns ready|pending|unavailable."""
    if _service_account() is None:
        return "unavailable"
    lat = float(latitude)
    lon = float(longitude)
    key = _drought_cache_key(lat, lon)
    if key in _DROUGHT_CACHE:
        return "ready"
    existing = _DROUGHT_FUTURES.get(key)
    if existing is not None and not existing.done():
        return "pending"

    def job():
        notes: list[str] = []
        try:
            values = _earth_engine_compute(lat, lon, notes)
            _DROUGHT_CACHE[key] = {"values": dict(values), "notes": list(notes)}
            return {"values": values, "notes": notes, "status": "ready"}
        except Exception as exc:
            # Do not cache the failure. A missing library or a short Earth Engine
            # outage would otherwise stay "ready" with blank indexes until restart.
            return {
                "values": {"spi": None, "spei": None},
                "notes": [f"Earth Engine did not return SPI/SPEI ({_safe(exc)})."],
                "status": "error",
                "error": _safe(exc),
            }
        finally:
            _DROUGHT_FUTURES.pop(key, None)

    _DROUGHT_FUTURES[key] = _DROUGHT_EXECUTOR.submit(job)
    return "pending"


def fetch_drought_indexes(latitude: float, longitude: float, wait_seconds: float = 20.0) -> dict:
    """Return SPI/SPEI when ready. Starts a background job if needed and optionally waits."""
    lat = float(latitude)
    lon = float(longitude)
    if not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError("Latitude must be between -90 and 90, and longitude between -180 and 180.")
    if _service_account() is None:
        return {
            "status": "unavailable",
            "values": {"spi": None, "spei": None},
            "note": "SPI and SPEI need an Earth Engine service account in fetch_config.json.",
            "drought_pending": False,
        }

    key = _drought_cache_key(lat, lon)
    cached = _DROUGHT_CACHE.get(key)
    if cached is not None:
        return {
            "status": "ready",
            "values": dict(cached["values"]),
            "note": " ".join(cached["notes"]),
            "drought_pending": False,
        }

    status = start_drought_fetch(lat, lon)
    future = _DROUGHT_FUTURES.get(key)
    wait_s = max(0.0, float(wait_seconds))
    if future is not None and wait_s > 0:
        try:
            result = future.result(timeout=wait_s)
            return {
                "status": result.get("status") or "ready",
                "values": dict(result.get("values") or {}),
                "note": " ".join(result.get("notes") or []),
                "drought_pending": False,
                "error": result.get("error"),
            }
        except FuturesTimeout:
            status = "pending"

    return {
        "status": status,
        "values": {"spi": None, "spei": None},
        "note": "SPI and SPEI are still loading from Earth Engine.",
        "drought_pending": status == "pending",
    }


def _safe(exc: Exception) -> str:
    text = str(exc).replace("\n", " ")
    return text[:240] or exc.__class__.__name__


def _config() -> dict:
    """Read optional local fetch_config.json, then overlay values from the environment.

    Preferred credentials live in `.env` (see `.env.example`):
      OPEN_METEO_API_KEY
      GEE_SERVICE_ACCOUNT_FILE   path to the Earth Engine JSON key
      GEE_SERVICE_ACCOUNT_JSON   full JSON text (alternative to the file)
    """
    load_env()
    data: dict = {}
    if CONFIG_PATH.exists():
        with CONFIG_PATH.open("r", encoding="utf-8") as handle:
            loaded = json.load(handle)
        if isinstance(loaded, dict):
            data = loaded
    env_key = os.environ.get("OPEN_METEO_API_KEY", "").strip()
    if env_key:
        data["open_meteo_api_key"] = env_key
    env_file = os.environ.get("GEE_SERVICE_ACCOUNT_FILE", "").strip()
    if env_file:
        data["gee_service_account"] = env_file
    return data


def _get_json(url: str, timeout: int = 20) -> dict:
    request = Request(url, headers={"User-Agent": "agriculture-hazard-dashboard/1.0"})
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:240]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"network error: {exc.reason}") from exc


def _meteo_hosts(customer: str, public: str, key: str) -> tuple[str, ...]:
    """Prefer the paid host only when an API key is present. Empty-key customer calls hang."""
    if key:
        return (customer, public)
    return (public,)


def _open_meteo(lat: float, lon: float, notes: list[str]) -> tuple[dict, list[dict]]:
    key = str(_config().get("open_meteo_api_key") or "").strip()
    hourly = [
        "temperature_2m",
        "relative_humidity_2m",
        "dew_point_2m",
        "soil_temperature_0cm",
        "wind_speed_10m",
        "wind_gusts_10m",
        "precipitation",
        "precipitation_probability",
        "visibility",
        "uv_index",
        "soil_moisture_0_to_1cm",
    ]
    daily = [
        "temperature_2m_max",
        "temperature_2m_min",
        "shortwave_radiation_sum",
        "uv_index_max",
    ]

    def load_forecast():
        return _meteo_request(
            hosts=_meteo_hosts(
                "https://customer-api.open-meteo.com/v1/forecast",
                "https://api.open-meteo.com/v1/forecast",
                key,
            ),
            key=key,
            lat=lat,
            lon=lon,
            hourly=hourly,
            daily=daily,
            extra={"forecast_days": 16, "past_days": 1},
        )

    # PM10 comes from a separate air-quality host that is often very slow and is
    # not used by the decision engine or dashboard, so it is not fetched here.
    payload, dropped = load_forecast()

    if dropped:
        notes.append("Open-Meteo omitted " + ", ".join(dropped) + ".")

    times = payload.get("hourly", {}).get("time") or []
    offset = int(payload.get("utc_offset_seconds") or 0)
    now_local = datetime.now(timezone.utc).astimezone(timezone(timedelta(seconds=offset))).replace(tzinfo=None)
    index = 0
    for i, stamp in enumerate(times):
        if datetime.fromisoformat(stamp) <= now_local:
            index = i
        else:
            break
    hourly_block = payload.get("hourly") or {}
    daily_block = payload.get("daily") or {}

    def current(name: str):
        series = hourly_block.get(name) or []
        for i in range(index, max(-1, index - 6), -1):
            if i < len(series) and series[i] is not None:
                return series[i]
        return None

    values: dict = {}
    tmax = _round(_daily_value(daily_block, "temperature_2m_max", now_local.date().isoformat()), 1)
    tmin = _round(_daily_value(daily_block, "temperature_2m_min", now_local.date().isoformat()), 1)
    current_temp = _round(current("temperature_2m"), 1)
    if tmax is not None:
        values["air_temp_c"] = tmax
        values["tmax_c"] = tmax
        notes.append("Air temperature is today's forecast maximum.")
    elif current_temp is not None:
        values["air_temp_c"] = current_temp
        values["tmax_c"] = current_temp
    if tmin is not None:
        values["tmin_c"] = tmin
    mapping = {
        "relative_humidity_2m": "rh_pct",
        "dew_point_2m": "dew_point_c",
        "wind_speed_10m": "wind_speed_kmh",
        "wind_gusts_10m": "wind_gust_kmh",
        "precipitation_probability": "rain_probability_pct",
        "visibility": "visibility_m",
    }
    for source, target in mapping.items():
        number = _round(current(source), 1)
        if number is not None:
            values[target] = number

    rain = _round(current("precipitation"), 2)
    if rain is not None:
        values["rain_rate_mm_h"] = rain
    rain_24 = _sum_window(hourly_block.get("precipitation") or [], index, 24)
    if rain_24 is not None:
        values["rain_24h_mm"] = round(rain_24, 2)

    lst = _round(current("soil_temperature_0cm"), 1)
    if lst is not None:
        values["surface_temp_c"] = lst

    # Prefer the daily maximum UV index (WHO exposure category for the day).
    # Current-hour UV understates risk overnight and early morning.
    uv = _round(_daily_value(daily_block, "uv_index_max", now_local.date().isoformat()), 1)
    if uv is None:
        uv = _round(current("uv_index"), 1)
    if uv is not None:
        values["uv_index"] = uv

    solar = _daily_value(daily_block, "shortwave_radiation_sum", now_local.date().isoformat())
    solar = _round(solar, 2)
    if solar is not None:
        values["solar_mj_m2_day"] = solar

    moisture = current("soil_moisture_0_to_1cm")
    if moisture is not None:
        porosity = 0.45
        wilting = 0.12
        field_capacity = 0.30
        saturation = min(100.0, max(0.0, float(moisture) / porosity * 100.0))
        available = (float(moisture) - wilting) / (field_capacity - wilting)
        values["soil_saturation_pct"] = round(saturation, 1)
        values["available_water_fraction"] = round(min(1.0, max(0.0, available)), 2)
        notes.append("Soil saturation and available water are estimates from the top centimetre of soil. Replace them if you have a field measurement.")

    hot = _consecutive(daily_block, "temperature_2m_max", now_local.date().isoformat(), lambda value: value >= 35)
    cold = _consecutive(daily_block, "temperature_2m_min", now_local.date().isoformat(), lambda value: value < 5)
    if hot is not None:
        values["hot_consecutive_days"] = hot
    if cold is not None:
        values["cold_consecutive_days"] = cold

    if index < len(times):
        values["forecast_time"] = _iso(datetime.fromisoformat(times[index]), offset)
    values["issue_time"] = _iso(now_local.replace(microsecond=0), offset)

    notes.append("Flood depth, waterlogging, and the supply ratio stay blank. Those are farm measurements.")
    notes.insert(
        0,
        "Weather was filled from Open-Meteo, including solar radiation and UV index. "
        "Crop, phase, and farm conditions were left as they are.",
    )
    days = _forecast_days(payload)
    if days:
        today = dict(days[0])
        for name in (
            "air_temp_c", "tmax_c", "tmin_c", "rh_pct", "rh_hours_above_90", "dew_point_c",
            "wind_speed_kmh", "wind_gust_kmh", "rain_probability_pct", "rain_rate_mm_h",
            "rain_24h_mm", "visibility_m", "solar_mj_m2_day", "uv_index", "soil_saturation_pct",
            "available_water_fraction",
        ):
            if values.get(name) is not None:
                today[name] = values[name]
        days[0] = today
    return values, days


def _river_flood(lat: float, lon: float, key: str, day: str, notes: list[str]) -> dict:
    """GloFAS discharge for the nearest river, scored as a return period. Not a depth."""
    blank = {"river_discharge_m3s": None, "flood_return_years": None}
    try:
        current_payload = _flood_request(key, lat, lon, {
            "daily": "river_discharge",
            "forecast_days": 7,
            "past_days": 2,
        })
    except Exception as exc:
        notes.append(f"River discharge was not available from the GloFAS flood feed ({_safe(exc)}).")
        return blank
    discharge = _discharge_on(current_payload, day)
    if discharge is None:
        notes.append("GloFAS did not return a river discharge for this point, so the flood boxes were cleared.")
        return blank
    values = {"river_discharge_m3s": round(discharge, 2)}
    try:
        history = _flood_request(key, lat, lon, {
            "daily": "river_discharge",
            "start_date": "1991-01-01",
            "end_date": "2020-12-31",
            "forecast_days": 0,
        })
        period = return_period_years(discharge, _annual_maxima(history))
    except Exception as exc:
        values["flood_return_years"] = None
        notes.append(f"River discharge was filled, but the return period could not be calculated ({_safe(exc)}).")
        return values
    if period is None:
        values["flood_return_years"] = None
        notes.append("River discharge was filled, but there is not enough 1991–2020 history to estimate a return period.")
        return values
    shown = min(100.0, period)
    values["flood_return_years"] = round(shown, 2)
    notes.append(
        f"Flooding uses GloFAS river discharge of {values['river_discharge_m3s']} m³/s, "
        f"about a {values['flood_return_years']}-year flow for 1991–2020. "
        "Open-Meteo does not provide flood depth or a flood probability. "
        "This is the nearest river cell, within about 5 km, not water depth on the site. You can edit either box."
    )
    return values


def _flood_request(key: str, lat: float, lon: float, params: dict) -> dict:
    hosts = _meteo_hosts(
        "https://customer-flood-api.open-meteo.com/v1/flood",
        "https://flood-api.open-meteo.com/v1/flood",
        key,
    )
    query_base = {
        "latitude": f"{lat:.6f}",
        "longitude": f"{lon:.6f}",
        "timezone": "auto",
    }
    query_base.update(params)
    errors = []
    use_key = key
    for _ in range(2):
        for host in hosts:
            query = dict(query_base)
            if use_key and "customer-" in host:
                query["apikey"] = use_key
            try:
                payload = _get_json(host + "?" + urlencode(query), timeout=30)
                if payload.get("error"):
                    raise RuntimeError(str(payload.get("reason") or payload)[:240])
                return payload
            except RuntimeError as exc:
                errors.append(str(exc))
        if use_key:
            use_key = ""
            hosts = _meteo_hosts(
                "https://customer-flood-api.open-meteo.com/v1/flood",
                "https://flood-api.open-meteo.com/v1/flood",
                "",
            )
            continue
        break
    raise RuntimeError(errors[-1][:300] if errors else "Flood API request failed")


def _discharge_on(payload: dict, day: str):
    daily = payload.get("daily") or {}
    times = daily.get("time") or []
    series = daily.get("river_discharge") or []
    if day in times:
        value = series[times.index(day)]
        return None if value is None else float(value)
    for stamp, value in zip(reversed(times), reversed(series)):
        if stamp <= day and value is not None:
            return float(value)
    for value in series:
        if value is not None:
            return float(value)
    return None


def _annual_maxima(payload: dict) -> list[float]:
    daily = payload.get("daily") or {}
    by_year: dict[int, float] = {}
    for stamp, value in zip(daily.get("time") or [], daily.get("river_discharge") or []):
        if value is None:
            continue
        year = int(str(stamp)[:4])
        number = float(value)
        by_year[year] = max(by_year.get(year, number), number)
    return list(by_year.values())


def return_period_years(current: float, annual_maxima: list[float]) -> float | None:
    """Gumbel return period of a discharge against yearly peak flows."""
    values = [float(value) for value in annual_maxima if value is not None and float(value) > 0]
    if current is None or len(values) < 15:
        return None
    current = float(current)
    if current != current:
        return None
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1)
    if variance <= 0:
        return 1.0 if current <= mean else 100.0
    beta = math.sqrt(variance) * math.sqrt(6) / math.pi
    if beta <= 0:
        return None
    location = mean - 0.5772156649 * beta
    z = (current - location) / beta
    if z > 40:
        return 100.0
    if z < -20:
        return 1.0
    exceedance = 1 - math.exp(-math.exp(-z))
    if exceedance <= 0.01:
        return 100.0
    return max(1.0, 1 / exceedance)


def _meteo_request(hosts, key, lat, lon, hourly, daily, extra=None, include_wind_unit=True):
    hourly = list(hourly)
    daily = list(daily)
    dropped: list[str] = []
    last_error = "Open-Meteo request failed"
    stripped_key = False
    for _ in range(14):
        params = {
            "latitude": f"{lat:.6f}",
            "longitude": f"{lon:.6f}",
            "timezone": "auto",
            "past_days": 16,
            "forecast_days": 2,
        }
        if include_wind_unit:
            params["wind_speed_unit"] = "kmh"
        if hourly:
            params["hourly"] = ",".join(hourly)
        if daily:
            params["daily"] = ",".join(daily)
        if extra:
            params.update(extra)
        errors = []
        for host in hosts:
            query = dict(params)
            if key and "customer-" in host:
                query["apikey"] = key
            url = host + "?" + urlencode(query)
            try:
                payload = _get_json(url)
                if payload.get("error"):
                    raise RuntimeError(str(payload.get("reason") or payload)[:240])
                return payload, dropped
            except RuntimeError as exc:
                errors.append(str(exc))
        last_error = " ".join(errors)
        removed = False
        for name in sorted(list(hourly) + list(daily), key=len, reverse=True):
            if name and name in last_error:
                if name in hourly:
                    hourly.remove(name)
                elif name in daily:
                    daily.remove(name)
                dropped.append(name)
                removed = True
                break
        if not removed:
            if key and not stripped_key:
                key = ""
                stripped_key = True
                # Drop paid hosts after a bad key so we do not hang on customer-* again.
                hosts = tuple(host for host in hosts if "customer-" not in host) or hosts
                continue
            raise RuntimeError(last_error[:300])
        if not hourly and not daily:
            raise RuntimeError(last_error[:300])
    raise RuntimeError(last_error[:300])


def _pm10(lat: float, lon: float, key: str):
    try:
        payload, _dropped = _meteo_request(
            hosts=_meteo_hosts(
                "https://customer-air-quality-api.open-meteo.com/v1/air-quality",
                "https://air-quality-api.open-meteo.com/v1/air-quality",
                key,
            ),
            key=key,
            lat=lat,
            lon=lon,
            hourly=["pm10"],
            daily=[],
            extra={"forecast_days": 1, "past_days": 1},
            include_wind_unit=False,
        )
    except Exception:
        return None
    times = payload.get("hourly", {}).get("time") or []
    series = payload.get("hourly", {}).get("pm10") or []
    offset = int(payload.get("utc_offset_seconds") or 0)
    now_local = datetime.now(timezone.utc).astimezone(timezone(timedelta(seconds=offset))).replace(tzinfo=None)
    index = 0
    for i, stamp in enumerate(times):
        if datetime.fromisoformat(stamp) <= now_local:
            index = i
    for i in range(index, max(-1, index - 6), -1):
        if i < len(series) and series[i] is not None:
            return float(series[i])
    return None


def _drought_cache_key(lat: float, lon: float) -> tuple[float, float]:
    return (round(lat, 1), round(lon, 1))


def _earth_engine(lat: float, lon: float, notes: list[str]) -> dict:
    """Compatibility wrapper used by older call sites."""
    cached = get_drought_cache(lat, lon)
    if cached is not None:
        notes.extend(cached["notes"])
        return dict(cached["values"])
    values = _earth_engine_compute(lat, lon, notes)
    key = _drought_cache_key(lat, lon)
    _DROUGHT_CACHE[key] = {"values": dict(values), "notes": list(notes)}
    return values


def _earth_engine_compute(lat: float, lon: float, notes: list[str]) -> dict:
    """Compute SPI/SPEI. SPEI and SPI run concurrently to cut wall-clock time."""
    ee = _earth_engine_client()
    point = ee.Geometry.Point([lon, lat])
    values: dict = {}
    local_notes: list[str] = []
    in_conus = 24.0 <= lat <= 50.0 and -125.0 <= lon <= -66.0
    # SPI and SPEI describe the same finished month. CHIRPS sets that month
    # between 50°S and 50°N; elsewhere the latest ERA5-Land month is used.
    if -50.0 <= lat <= 50.0:
        target_year, target_month = _chirps_target_month(ee, "UCSB-CHG/CHIRPS/DAILY")
    else:
        target_year, target_month = _era5_target_month(ee)

    def load_spei():
        spei_notes: list[str] = []
        if in_conus:
            try:
                image = ee.ImageCollection("GRIDMET/DROUGHT").sort("system:time_start", False).first()
                payload = ee.Dictionary({
                    "sample": image.select(["spei30d"]).reduceRegion(
                        ee.Reducer.first(), point, 4000, bestEffort=True, maxPixels=1e6
                    ),
                    "date": ee.Date(image.get("system:time_start")).format("d MMM YYYY"),
                }).getInfo() or {}
                spei = _first_number(payload.get("sample") or {}, ("spei30d",))
                if spei is not None:
                    when = payload.get("date") or "the latest published day"
                    return round(spei, 2), [
                        f"SPEI is the GRIDMET 30-day index for {when} at this point in the contiguous United States. "
                        "It is not a forecast. You can edit the box."
                    ]
            except Exception as exc:
                spei_notes.append(f"GRIDMET drought was not available ({_safe(exc)}).")
        try:
            spei, spei_note = _era5_spei(ee, point, lat, target_year, target_month)
            if spei is not None:
                return round(float(spei), 2), [spei_note] if spei_note else []
            if spei_note:
                spei_notes.append(spei_note)
        except Exception as exc:
            spei_notes.append(f"Calculated SPEI was not available ({_safe(exc)}).")
        try:
            image = ee.ImageCollection("CSIC/SPEI/2_11").sort("system:time_start", False).first()
            payload = ee.Dictionary({
                "sample": image.select(["SPEI_01_month"]).reduceRegion(
                    ee.Reducer.first(), point, 50000, bestEffort=True, maxPixels=1e6
                ),
                "date": ee.Date(image.get("system:time_start")).format("MMMM YYYY"),
            }).getInfo() or {}
            spei = _first_number(payload.get("sample") or {}, ("SPEI_01_month",))
            if spei is not None:
                when = payload.get("date") or "its latest published month"
                return round(spei, 2), [
                    f"SPEI is the global SPEIbase 1-month index for {when}. "
                    "That dataset is behind the current month. It is not a forecast. You can edit the box."
                ]
            spei_notes.append("Global SPEI was not available at this point.")
        except Exception as exc:
            spei_notes.append(f"Global SPEI was not available ({_safe(exc)}).")
        return None, spei_notes

    def load_spi():
        try:
            spi, spi_note = _chirps_spi(ee, point, lat, target_year, target_month)
            return spi, [spi_note] if spi_note else []
        except Exception as exc:
            return None, [f"SPI was cleared because the CHIRPS calculation failed ({_safe(exc)})."]

    # Concurrent EE getInfo calls usually cut total wait roughly in half.
    with ThreadPoolExecutor(max_workers=2) as pool:
        spei_future = pool.submit(load_spei)
        spi_future = pool.submit(load_spi)
        spei, spei_notes = spei_future.result()
        spi, spi_notes = spi_future.result()

    local_notes.extend(spei_notes)
    local_notes.extend(spi_notes)
    if spei is not None:
        values["spei"] = spei
    else:
        values["spei"] = None
        if not any("SPEI" in note or "GRIDMET" in note for note in local_notes):
            local_notes.append("SPEI was cleared because Earth Engine did not return a value for this point.")

    if spi is None:
        values["spi"] = None
        if not any(note.startswith("SPI") for note in local_notes):
            local_notes.append("SPI was cleared because CHIRPS did not return enough rainfall history at this point.")
    else:
        values["spi"] = round(float(spi), 2)

    notes.extend(local_notes)
    return values


def _chirps_spi(ee, point, lat: float, year: int | None = None, month: int | None = None):
    """One-month SPI from CHIRPS against the 1991–2020 same-month record.

    Uses a single multi-band reduceRegion (faster than getRegion over many years).
    Target month comes from the latest CHIRPS image, not wall-clock time, because
    CHIRPS usually lags the calendar by several weeks.
    """
    if lat < -50 or lat > 50:
        return None, "SPI was cleared. CHIRPS rainfall covers 50°S to 50°N, so this point is outside that map."
    collection = "UCSB-CHG/CHIRPS/DAILY"
    if year is None or month is None:
        year, month = _chirps_target_month(ee, collection)
    years = list(range(1991, 2021))
    if year not in years and year >= 1981:
        years.append(year)
    month_number = ee.Number(month)

    def month_image(raw_year):
        image_year = ee.Number(raw_year).toInt()
        start = ee.Date.fromYMD(image_year, month_number, 1)
        end = start.advance(1, "month")
        daily = ee.ImageCollection(collection).filterDate(start, end).select("precipitation")
        return (
            daily.sum()
            .rename(ee.String("y").cat(image_year.format("%d")))
            .set("year", image_year)
            .set("days", daily.size())
        )

    stacked = ee.ImageCollection(ee.List(years).map(month_image)).toBands()
    # 10 km scale + bestEffort keeps the SPI sample fast enough for the dashboard.
    sampled = stacked.reduceRegion(
        reducer=ee.Reducer.first(),
        geometry=point,
        scale=10000,
        bestEffort=True,
        maxPixels=1e6,
    ).getInfo() or {}

    by_year = _sample_years(sampled)
    current = by_year.get(year)
    history = [by_year[item] for item in range(1991, 2021) if item in by_year and item != year]
    spi = spi_from_series(current, history)
    label = f"{calendar.month_name[month]} {year}"
    if spi is None:
        return None, f"SPI was cleared. CHIRPS did not have a long enough {label} rainfall record at this point."
    return spi, (
        f"SPI is the 1-month index for {label}, calculated from CHIRPS rainfall against the same month in 1991–2020. "
        "It is not a forecast. You can edit the box."
    )


def _chirps_target_month(ee, collection: str) -> tuple[int, int]:
    """Return the latest month that CHIRPS has finished publishing."""
    try:
        millis = (
            ee.ImageCollection(collection)
            .sort("system:time_start", False)
            .first()
            .get("system:time_start")
            .getInfo()
        )
    except Exception:
        millis = None
    if millis is None:
        # CHIRPS commonly lags ~1 month; keep a calendar fallback if metadata is missing.
        return _last_complete_month(datetime.now(timezone.utc) - timedelta(days=35))
    latest = datetime.fromtimestamp(float(millis) / 1000.0, tz=timezone.utc)
    return _last_complete_month(latest)


def _last_complete_month(latest: datetime) -> tuple[int, int]:
    last_day = calendar.monthrange(latest.year, latest.month)[1]
    year, month = latest.year, latest.month
    if latest.day < last_day:
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return year, month


def _era5_target_month(ee) -> tuple[int, int]:
    """Latest complete ERA5-Land month. Images are dated the first of that month."""
    try:
        millis = (
            ee.ImageCollection("ECMWF/ERA5_LAND/MONTHLY_AGGR")
            .sort("system:time_start", False)
            .first()
            .get("system:time_start")
            .getInfo()
        )
    except Exception:
        millis = None
    if millis is None:
        return _last_complete_month(datetime.now(timezone.utc) - timedelta(days=20))
    latest = datetime.fromtimestamp(float(millis) / 1000.0, tz=timezone.utc)
    return latest.year, latest.month


def _era5_spei(ee, point, lat: float, year: int, month: int):
    """One-month SPEI for the same month as SPI.

    SPEIbase (CSIC/SPEI/2_11) currently ends in December 2024, so it cannot
    describe the current month. Rainfall is CHIRPS where that map exists, so
    SPEI uses the same rain as SPI. Potential evaporation is ERA5-Land.
    Outside the CHIRPS latitudes, both terms come from ERA5-Land.
    """
    collection = "ECMWF/ERA5_LAND/MONTHLY_AGGR"
    use_chirps = -50.0 <= lat <= 50.0
    years = list(range(1991, 2021))
    if year not in years and year >= 1950:
        years.append(year)
    month_number = ee.Number(month)

    def month_image(raw_year):
        image_year = ee.Number(raw_year).toInt()
        start = ee.Date.fromYMD(image_year, month_number, 1)
        end = start.advance(1, "month")
        monthly = ee.ImageCollection(collection).filterDate(start, end)
        era = ee.Image(ee.Algorithms.If(
            monthly.size().gt(0),
            monthly.first(),
            ee.Image.constant([0, 0]).rename(["total_precipitation_sum", "potential_evaporation_sum"]).selfMask(),
        ))
        # potential_evaporation_sum is negative (upward flux), so negating it
        # gives potential evaporation in millimetres.
        pet_mm = era.select("potential_evaporation_sum").multiply(-1000)
        if use_chirps:
            rain_mm = ee.ImageCollection("UCSB-CHG/CHIRPS/DAILY").filterDate(start, end).select("precipitation").sum()
        else:
            rain_mm = era.select("total_precipitation_sum").multiply(1000)
        return rain_mm.subtract(pet_mm).rename(ee.String("y").cat(image_year.format("%d")))

    stacked = ee.ImageCollection(ee.List(years).map(month_image)).toBands()
    sampled = stacked.reduceRegion(
        reducer=ee.Reducer.first(),
        geometry=point,
        scale=11132,
        bestEffort=True,
        maxPixels=1e6,
    ).getInfo() or {}
    by_year = _sample_years(sampled)
    current = by_year.get(year)
    history = [by_year[item] for item in range(1991, 2021) if item in by_year and item != year]
    spei = spei_from_series(current, history)
    label = f"{calendar.month_name[month]} {year}"
    if spei is None:
        return None, f"SPEI was cleared. There was not a long enough {label} water-balance record at this point."
    rain_source = "CHIRPS rainfall" if use_chirps else "ERA5-Land rainfall"
    return spei, (
        f"SPEI is the 1-month index for {label}, calculated from {rain_source} minus ERA5-Land potential evaporation "
        "against the same month in 1991–2020. It is not a forecast. You can edit the box."
    )


def _sample_years(sampled: dict) -> dict[int, float]:
    """Read stacked band names such as '0_y1991' back into a year map."""
    by_year: dict[int, float] = {}
    for key, value in sampled.items():
        if value is None:
            continue
        digits = "".join(ch for ch in str(key) if ch.isdigit())
        if len(digits) < 4:
            continue
        try:
            by_year[int(digits[-4:])] = float(value)
        except (TypeError, ValueError):
            continue
    return by_year


def spei_from_series(current, history) -> float | None:
    """Vicente-Serrano SPEI: generalized logistic fit on the water balance, then the normal score."""
    if current is None:
        return None
    sample = []
    for value in history:
        if value is None:
            continue
        number = float(value)
        if number == number:
            sample.append(number)
    if len(sample) < 20:
        return None
    current = float(current)
    if current != current:
        return None
    fitted = _log_logistic_parameters(sample)
    if fitted is None:
        return None
    alpha, shape, location = fitted
    if abs(shape) < 1e-4:
        argument = (current - location) / alpha
    else:
        inside = 1 - shape * (current - location) / alpha
        if inside <= 0:
            # Past the fitted bound: drier than the lower bound, or wetter than the upper bound.
            cumulative = 1e-6 if shape < 0 else 1 - 1e-6
            return statistics.NormalDist().inv_cdf(cumulative)
        argument = -math.log(inside) / shape
    cumulative = 1.0 / (1.0 + math.exp(-argument))
    cumulative = min(1 - 1e-6, max(1e-6, cumulative))
    return statistics.NormalDist().inv_cdf(cumulative)


def _log_logistic_parameters(sample: list[float]):
    """Hosking L-moment fit of the generalized logistic used by SPEI."""
    ordered = sorted(sample)
    count = len(ordered)
    if count < 20:
        return None
    b0 = sum(ordered) / count
    b1 = sum(ordered[i] * i / (count - 1) for i in range(count)) / count
    b2 = sum(ordered[i] * i * (i - 1) / ((count - 1) * (count - 2)) for i in range(count)) / count
    scale_l = (2 * b1) - b0
    skew_l = (6 * b2) - (6 * b1) + b0
    if scale_l <= 1e-9:
        return None
    shape = -skew_l / scale_l
    if abs(shape) < 1e-4:
        return scale_l, 0.0, b0
    alpha = scale_l * math.sin(math.pi * shape) / (math.pi * shape)
    if alpha <= 0 or alpha != alpha:
        return None
    location = b0 - alpha * (1 / shape - math.pi / math.sin(math.pi * shape))
    if location != location:
        return None
    return alpha, shape, location


def spi_from_series(current, history) -> float | None:
    """McKee SPI: gamma fit on positive rainfall, then the standard-normal score."""
    if current is None:
        return None
    sample = []
    for value in history:
        if value is None:
            continue
        number = float(value)
        if number >= 0 and number == number:
            sample.append(number)
    if len(sample) < 20:
        return None
    current = float(current)
    if current < 0 or current != current:
        return None
    zeros = sum(1 for value in sample if value <= 0)
    positive = [value for value in sample if value > 0]
    probability_zero = zeros / len(sample)
    if current <= 0:
        cumulative = probability_zero if probability_zero > 0 else 1 / (len(sample) + 1)
    else:
        if len(positive) < 8:
            return None
        mean = sum(positive) / len(positive)
        log_mean = sum(math.log(value) for value in positive) / len(positive)
        shape_gap = math.log(mean) - log_mean
        if shape_gap < 1e-6:
            return None
        shape = (1 + math.sqrt(1 + 4 * shape_gap / 3)) / (4 * shape_gap)
        scale = mean / shape
        gamma_probability = _gamma_cdf(current, shape, scale)
        cumulative = probability_zero + (1 - probability_zero) * gamma_probability
    cumulative = min(1 - 1e-6, max(1e-6, cumulative))
    return statistics.NormalDist().inv_cdf(cumulative)


def _gamma_cdf(x: float, shape: float, scale: float) -> float:
    if x <= 0:
        return 0.0
    return _regularized_gamma_p(shape, x / scale)


def _regularized_gamma_p(shape: float, x: float) -> float:
    if x <= 0 or shape <= 0:
        return 0.0
    log_scale = -x + shape * math.log(x) - math.lgamma(shape)
    if x < shape + 1:
        term = 1.0 / shape
        total = term
        for i in range(1, 200):
            term *= x / (shape + i)
            total += term
            if abs(term) < abs(total) * 1e-12:
                break
        return max(0.0, min(1.0, total * math.exp(log_scale)))
    fraction = x + 1 - shape
    c = 1e30
    d = 1.0 / fraction
    estimate = d
    for i in range(1, 200):
        numerator = -i * (i - shape)
        fraction += 2
        d = numerator * d + fraction
        if abs(d) < 1e-30:
            d = 1e-30
        c = fraction + numerator / c
        if abs(c) < 1e-30:
            c = 1e-30
        d = 1.0 / d
        delta = d * c
        estimate *= delta
        if abs(delta - 1) < 1e-12:
            break
    return max(0.0, min(1.0, 1 - math.exp(log_scale) * estimate))


def _service_account():
    """Return the service-account JSON text, or None when no account is configured.

    Resolution order:
      1. GEE_SERVICE_ACCOUNT_JSON in the environment / `.env`
      2. GEE_SERVICE_ACCOUNT_FILE path in the environment / `.env`
      3. gee_service_account path in optional fetch_config.json
    """
    load_env()
    raw = os.environ.get("GEE_SERVICE_ACCOUNT_JSON", "").strip()
    if raw:
        return raw
    name = (
        os.environ.get("GEE_SERVICE_ACCOUNT_FILE", "").strip()
        or str(_config().get("gee_service_account") or "").strip()
    )
    if not name or name.startswith("your-"):
        return None
    key_path = Path(name)
    if not key_path.is_absolute():
        key_path = ROOT / key_path
    if not key_path.is_file():
        return None
    return key_path.read_text(encoding="utf-8")


def _earth_engine_client():
    global _EE
    if _EE is not None:
        return _EE
    import ee

    raw = _service_account()
    if not raw:
        raise FileNotFoundError("No Earth Engine service account is configured.")
    info = json.loads(raw)
    credentials = ee.ServiceAccountCredentials(info["client_email"], key_data=raw)
    ee.Initialize(credentials, project=info.get("project_id"))
    _EE = ee
    return ee


def _first_number(sampled: dict, names: tuple[str, ...]):
    for name in names:
        value = sampled.get(name)
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number != number:
            continue
        return number
    return None


def _round(value, digits: int):
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


def _at(daily: dict, name: str, day: str):
    times = daily.get("time") or []
    series = daily.get(name) or []
    if day not in times:
        return None
    return series[times.index(day)]


def _soil_estimate(moisture) -> dict:
    porosity = 0.45
    wilting = 0.12
    field_capacity = 0.30
    saturation = min(100.0, max(0.0, float(moisture) / porosity * 100.0))
    available = (float(moisture) - wilting) / (field_capacity - wilting)
    return {
        "soil_saturation_pct": round(saturation, 1),
        "available_water_fraction": round(min(1.0, max(0.0, available)), 2),
    }


def _forecast_days(payload: dict, limit: int = 15) -> list[dict]:
    """One row per forecast day, starting today. SPI and SPEI are added by the caller."""
    daily = payload.get("daily") or {}
    hourly = payload.get("hourly") or {}
    dates = daily.get("time") or []
    times = hourly.get("time") or []
    offset = int(payload.get("utc_offset_seconds") or 0)
    now_local = datetime.now(timezone.utc).astimezone(timezone(timedelta(seconds=offset))).replace(tzinfo=None)
    today = now_local.date().isoformat()
    by_date: dict[str, list[int]] = {}
    for index, stamp in enumerate(times):
        by_date.setdefault(str(stamp)[:10], []).append(index)

    def hourly_values(name: str, indexes: list[int]) -> list[float]:
        series = hourly.get(name) or []
        found = []
        for index in indexes:
            if index < len(series) and series[index] is not None:
                found.append(float(series[index]))
        return found

    rows = []
    for date in dates:
        if str(date) < today or len(rows) >= limit:
            continue
        indexes = by_date.get(str(date), [])
        rh = hourly_values("relative_humidity_2m", indexes)
        dew = hourly_values("dew_point_2m", indexes)
        temps = hourly_values("temperature_2m", indexes)
        wind = hourly_values("wind_speed_10m", indexes)
        gust = hourly_values("wind_gusts_10m", indexes)
        rain = hourly_values("precipitation", indexes)
        probability = hourly_values("precipitation_probability", indexes)
        visibility = hourly_values("visibility", indexes)
        moisture = hourly_values("soil_moisture_0_to_1cm", indexes)
        row = {
            "forecast_time": _iso(datetime.fromisoformat(f"{date}T12:00:00"), offset),
            "air_temp_c": _round(_at(daily, "temperature_2m_max", date), 1),
            "tmax_c": _round(_at(daily, "temperature_2m_max", date), 1),
            "tmin_c": _round(_at(daily, "temperature_2m_min", date), 1),
        }
        if rh:
            row["rh_pct"] = round(max(rh), 1)
            row["rh_hours_above_90"] = sum(1 for value in rh if value >= 90)
        if dew:
            if temps:
                row["dew_point_c"] = round(dew[min(temps.index(max(temps)), len(dew) - 1)], 1)
            else:
                row["dew_point_c"] = round(max(dew), 1)
        if wind:
            row["wind_speed_kmh"] = round(max(wind), 1)
        if gust:
            row["wind_gust_kmh"] = round(max(gust), 1)
        if rain:
            row["rain_rate_mm_h"] = round(max(rain), 2)
            row["rain_24h_mm"] = round(sum(rain), 2)
        if probability:
            row["rain_probability_pct"] = round(max(probability), 1)
        if visibility:
            row["visibility_m"] = round(min(visibility), 0)
        solar = _round(_at(daily, "shortwave_radiation_sum", date), 2)
        if solar is not None:
            row["solar_mj_m2_day"] = solar
        uv = _round(_at(daily, "uv_index_max", date), 1)
        if uv is None:
            uv_hours = hourly_values("uv_index", indexes)
            if uv_hours:
                uv = round(max(uv_hours), 1)
        if uv is not None:
            row["uv_index"] = uv
        if moisture:
            row.update(_soil_estimate(moisture[-1]))
        rows.append({key: value for key, value in row.items() if value is not None})
    return rows


def _sum_window(series: list, index: int, hours: int):
    if not series or index < 0:
        return None
    start = max(0, index - hours + 1)
    chunk = [float(value) for value in series[start:index + 1] if value is not None]
    if not chunk:
        return None
    return sum(chunk)


def _daily_value(daily: dict, name: str, today: str):
    times = daily.get("time") or []
    series = daily.get(name) or []
    if today in times:
        value = series[times.index(today)]
        return value
    for stamp, value in zip(reversed(times), reversed(series)):
        if stamp <= today and value is not None:
            return value
    return None


def _consecutive(daily: dict, name: str, today: str, predicate) -> int | None:
    times = daily.get("time") or []
    series = daily.get(name) or []
    pairs = [(stamp, value) for stamp, value in zip(times, series) if stamp <= today]
    if not pairs:
        return None
    count = 0
    for _stamp, value in reversed(pairs):
        if value is None or not predicate(float(value)):
            break
        count += 1
    return count


def _iso(moment: datetime, offset_seconds: int) -> str:
    sign = "+" if offset_seconds >= 0 else "-"
    absolute = abs(int(offset_seconds))
    hours, minutes = divmod(absolute // 60, 60)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + f"{sign}{hours:02d}:{minutes:02d}"
