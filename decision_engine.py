from __future__ import annotations

import csv
import json
import math
import re
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import yaml

HAZARDS = [
    "Heatwave", "ExtremeWind", "WindGust", "HeavyRainfall", "Flooding",
    "Humidity", "DewPoint", "DustStorm", "SolarRadiation", "Drought",
    "SoilMoisture",
]
HAZARD_LABEL = {
    "Heatwave": "heat",
    "ExtremeWind": "wind",
    "WindGust": "wind gusts",
    "HeavyRainfall": "heavy rain",
    "Flooding": "flooding",
    "Humidity": "humidity",
    "DewPoint": "dew point",
    "DustStorm": "dust",
    "SolarRadiation": "solar radiation",
    "Drought": "drought",
    "SoilMoisture": "soil moisture",
    "WaterSupply": "water supply",
    "NightTemperature": "night temperature",
    "LeafWetness": "leaf wetness",
    "PowerFailure": "power failure",
}
COMPANION_HAZARDS = ["WaterSupply", "NightTemperature", "LeafWetness", "PowerFailure", "SoilMoistureDry", "SoilMoistureWet"]
# WHO UV worker rules (UV-W*) advise people; they must not raise the crop/facility score.
_WORKER_RULE_PREFIXES = ("UV-W",)
# Lodging hard stops apply only while a standing canopy can lodge (Baker/Berry-type screens).
# Land preparation, sowing, and early seedling stands are excluded.
_LODGING_PHASES = {
    "cool_cereals": frozenset({
        "vegetative_growth", "flowering", "grain_filling", "maturity", "harvest",
    }),
    "warm_cereals": frozenset({
        "vegetative_growth", "tasseling_flowering", "grain_filling", "maturity", "harvest",
    }),
    "pulses": frozenset({
        "flowering", "pod_seed_development", "maturity", "harvest",
    }),
}
# Tomato night-temperature reproductive screen (Peet / FAO greenhouse guidance).
_TOMATO_NIGHT_PHASES = frozenset({
    "flowering", "tuber_bulb_fruit_development", "fruit_set", "harvest",
})
# Map API/rule phase aliases onto catalogue phase ids used for susceptibility and heat.
_PHASE_ALIASES = {
    "warm_cereals": {
        "flowering": "tasseling_flowering",
    },
    "vegetables": {
        "fruit_set": "tuber_bulb_fruit_development",
        "tuber_initiation": "tuber_bulb_fruit_development",
        "tuber_bulking": "tuber_bulb_fruit_development",
    },
    "pulses": {
        "pod_development": "pod_seed_development",
        "reproductive": "flowering",
    },
}

CRITICAL = "CRITICAL/EMERGENCY"
RESTRICT = "MITIGATE/RESTRICT"
CAUTION = "CAUTION/PREPARE"
MONITOR = "MONITOR"
NORMAL = "NORMAL"
_DECISION_RANK = {NORMAL: 0, MONITOR: 1, CAUTION: 2, RESTRICT: 3, CRITICAL: 5}
_RANK_SCORE = {1: 20.0, 2: 40.0, 3: 60.0, 5: 100.0}
_ALIASES = {
    "NORMAL": NORMAL, "MONITOR": MONITOR, "CAUTION": CAUTION, "CAUTION/PREPARE": CAUTION,
    "RESTRICT": RESTRICT, "MITIGATE/RESTRICT": RESTRICT, "CRITICAL": CRITICAL,
    "CRITICAL/EMERGENCY": CRITICAL, "STOP": CRITICAL, "STOP/CRITICAL": CRITICAL,
}


def _num(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"true", "1", "yes", "y"}:
        return True
    if text in {"false", "0", "no", "n"}:
        return False
    return None


def _slug(value: Any) -> str:
    text = str(value or "").strip().lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def _canon(decision: str) -> str:
    return _ALIASES.get(str(decision or "").strip(), str(decision or NORMAL))


def _decision_rank(decision: str) -> int:
    return _DECISION_RANK.get(_canon(decision), 0)


def decision_from_score(score: float) -> str:
    if score >= 80:
        return CRITICAL
    if score >= 60:
        return RESTRICT
    if score >= 40:
        return CAUTION
    if score >= 20:
        return MONITOR
    return NORMAL


def ratio_score(value: Optional[float], limit: Optional[float]) -> Optional[float]:
    if value is None or limit is None or limit <= 0:
        return None
    ratio = value / limit
    if ratio < 0.60:
        return 0.0
    if ratio < 0.80:
        return 25.0
    if ratio < 0.90:
        return 50.0
    if ratio < 1.00:
        return 75.0
    return 100.0


def continuous_span(value: Optional[float], safe: Optional[float], severe: Optional[float]) -> Optional[float]:
    if value is None or safe is None or severe is None or safe == severe:
        return None
    share = (float(value) - float(safe)) / (float(severe) - float(safe))
    return max(0.0, min(100.0, share * 100.0))


def _band_edges(bands: List[Dict[str, Any]]) -> Tuple[float, float]:
    zero = next(band for band in bands if float(band["score"]) == 0)
    top = next(band for band in bands if float(band["score"]) == 100)

    def anchor(band: Dict[str, Any]) -> float:
        if "min" in band and "max" not in band:
            return float(band["min"])
        if "max" in band and "min" not in band:
            return float(band["max"])
        return (float(band["min"]) + float(band["max"])) / 2

    return anchor(zero), anchor(top)


def continuous_band(value: Optional[float], bands: List[Dict[str, Any]]) -> Optional[float]:
    if value is None:
        return None
    safe, severe = _band_edges(bands)
    return continuous_span(value, safe, severe)


def _lerp_knots(value: float, knots: List[Tuple[float, float]]) -> float:
    ordered = sorted(knots, key=lambda point: point[0])
    if value <= ordered[0][0]:
        return ordered[0][1]
    if value >= ordered[-1][0]:
        return ordered[-1][1]
    for (left, left_score), (right, right_score) in zip(ordered, ordered[1:]):
        if right == left:
            continue
        if left <= value <= right:
            return left_score + (value - left) / (right - left) * (right_score - left_score)
    return ordered[-1][1]


def sliding_ratio(value: Optional[float], limit: Optional[float]) -> Optional[float]:
    if value is None or limit is None or limit <= 0:
        return None
    score = _lerp_knots(float(value) / float(limit), [(0.60, 0.0), (0.80, 25.0), (0.90, 50.0), (1.00, 100.0)])
    return max(0.0, min(100.0, score))


def sliding_band(value: Optional[float], bands: List[Dict[str, Any]]) -> Optional[float]:
    if value is None:
        return None
    safe, severe = _band_edges(bands)
    higher_is_worse = severe > safe
    collapsed: Dict[float, float] = {}
    for band in bands:
        score = float(band["score"])
        edge = band["max"] if "max" in band else band["min"]
        if not higher_is_worse:
            edge = band["min"] if "min" in band else band["max"]
        key = round(float(edge), 6)
        collapsed[key] = max(collapsed.get(key, score), score)
    return max(0.0, min(100.0, _lerp_knots(float(value), list(collapsed.items()))))


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    text = f"{number:.2f}".rstrip("0").rstrip(".")
    return text if text not in {"", "-"} else "0"


def _peak(values: Iterable[Optional[float]]) -> float:
    numbers = [float(value) for value in values if value is not None]
    return max(numbers) if numbers else 0.0


def _band_score(value: Optional[float], bands: List[Dict[str, Any]]) -> Optional[float]:
    if value is None:
        return None
    for band in bands:
        lo = band.get("min", -math.inf)
        hi = band.get("max", math.inf)
        if lo <= value <= hi:
            return float(band["score"])
    return None


def _compare(left: Any, op: str, right: Any) -> bool:
    if op in {"==", "="}:
        return left == right
    if op == "!=":
        return left != right
    if op == "in":
        options = right if isinstance(right, (list, tuple)) else [right]
        return str(left or "").strip().lower() in {str(item).strip().lower() for item in options}
    left_n = _num(left)
    right_n = _num(right)
    if left_n is None or right_n is None:
        return False
    if op == ">":
        return left_n > right_n
    if op == ">=":
        return left_n >= right_n
    if op == "<":
        return left_n < right_n
    if op == "<=":
        return left_n <= right_n
    raise ValueError(f"Unsupported operator: {op}")


def _thi(temp_c: Optional[float], rh_pct: Optional[float]) -> Optional[float]:
    if temp_c is None or rh_pct is None:
        return None
    return (1.8 * temp_c + 32) - (0.55 - 0.0055 * rh_pct) * (1.8 * temp_c - 26)


def _heat_function(temp: Optional[float], onset: Optional[float], critical: Optional[float]) -> Optional[float]:
    if temp is None or onset is None or critical is None or critical == onset:
        return None
    if temp <= onset:
        return 0.0
    if temp >= critical:
        return 100.0
    return max(0.0, min(100.0, 100.0 * (temp - onset) / (critical - onset)))


class HazardDecisionEngine:
    def __init__(self, rules_path: str | Path, overrides_path: str | Path | None = None, catalogue_path: str | Path | None = None):
        self.rules_path = Path(rules_path)
        with self.rules_path.open("r", encoding="utf-8") as handle:
            self.rules = yaml.safe_load(handle)
        self.components = deepcopy(self.rules["components"])
        self.global_scoring = self.rules["global_scoring"]
        self.lambdas = self.rules["interaction_lambdas"]
        self.comp_weights = self.rules["composite_weights"]
        catalogue_file = Path(catalogue_path) if catalogue_path else self.rules_path.parent / "catalogue_susceptibility.json"
        with catalogue_file.open("r", encoding="utf-8") as handle:
            catalogue = json.load(handle)
        for cid, cfg in self.components.items():
            source = catalogue["components"][cid]
            cfg["susceptibility"] = {
                hazard: float(source["overall"].get(hazard, 0))
                for hazard in HAZARDS
            }
            profiles = deepcopy(source.get("profiles") or {})
            for phases in profiles.values():
                for phase in phases.values():
                    raw = phase.get("susceptibility") or {}
                    phase["susceptibility"] = {
                        hazard: float(raw.get(hazard, 0)) for hazard in HAZARDS
                    }
            cfg["profiles"] = profiles
        if overrides_path:
            path = Path(overrides_path)
            if path.exists():
                with path.open("r", encoding="utf-8") as handle:
                    overrides = yaml.safe_load(handle) or {}
                for cid, values in (overrides.get("components") or {}).items():
                    if cid in self.components:
                        self.components[cid]["limits"].update(values or {})
        self.supplement_path = self.apply_rule_supplement()

    def apply_rule_supplement(self, path: str | Path | None = None) -> Optional[Path]:
        """Merge solar/UV context rules. Existing rule ids on a component are skipped."""
        candidates: List[Path] = []
        if path:
            candidates.append(Path(path))
        root = self.rules_path.parent
        candidates.extend([
            root / "solar_uv_rule_supplement.yaml",
            root.parent / "agridecision" / "solar_uv_rule_supplement.yaml",
        ])
        supplement_file = next((item for item in candidates if item.is_file()), None)
        if supplement_file is None:
            import os
            if os.environ.get("VERCEL") or os.environ.get("REQUIRE_SOLAR_UV_SUPPLEMENT", "").strip() in {"1", "true", "yes"}:
                raise FileNotFoundError(
                    "solar_uv_rule_supplement.yaml is required in this environment and was not found."
                )
            return None
        with supplement_file.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
        for group in data.get("context_rule_groups") or []:
            rules = group.get("rules") or []
            if not rules:
                continue
            for cid in group.get("components") or []:
                cfg = self.components.get(cid)
                if cfg is None:
                    continue
                bucket = cfg.setdefault("context_rules", [])
                existing = {str(rule.get("id")) for rule in bucket if isinstance(rule, dict)}
                for rule in rules:
                    if not isinstance(rule, dict) or not rule.get("id"):
                        continue
                    rule_id = str(rule["id"])
                    if rule_id in existing:
                        continue
                    bucket.append(deepcopy(rule))
                    existing.add(rule_id)
        return supplement_file

    def _bands(self, name: str) -> List[Dict[str, Any]]:
        return self.global_scoring[name]["bands"]

    def _derive(self, row: Dict[str, Any]) -> Dict[str, Any]:
        derived = dict(row)
        numeric_keys = [
            "air_temp_c", "tmax_c", "tmin_c", "rh_pct", "rh_hours_above_90", "dew_point_c",
            "surface_temp_c", "house_temp_c", "greenhouse_temp_c", "wind_speed_kmh", "wind_gust_kmh",
            "rain_probability_pct", "rain_rate_mm_h", "rain_24h_mm", "visibility_m", "uv_index",
            "solar_mj_m2_day", "spi", "spei", "soil_saturation_pct",
            "available_water_fraction", "dr_raw", "raw_fraction",
            "water_supply_ratio", "irrigation_supply_ratio", "waterlogging_duration_h",
            "waterlogging_duration_d", "flood_depth_m", "moving_floodwater_depth_m",
            "grain_moisture_pct", "product_temperature_deviation_c", "verified_design_wind_kmh",
            "drainage_capacity_mm_day", "forecast_runoff_mm", "inflow_capacity_ratio",
            "cultivar_chill_requirement", "local_safe_winter_chill", "leaf_wetness_hours",
            "hours_above_33_7", "curing_setpoint_c", "setpoint_deviation_c", "product_temp_c",
            "setpoint_c", "commodity_safe_moisture_limit", "fruit_surface_temp_c",
        ]
        for key in numeric_keys:
            if key in derived:
                derived[key] = _num(derived[key])
        bool_keys = [
            "active_rain", "harvest_active", "uncontrolled_submergence", "floodwater_is_moving",
            "electrical_pump_exposed_to_floodwater", "source_contaminated_or_unsafe", "drainage_blocked",
            "visible_soil_pumping", "field_traffic_causes_deep_rutting", "machinery_support_unstable",
            "active_erosion_or_gully_failure", "livestock_housing_or_escape_route_flooded",
            "drinking_water_unavailable", "active_cooling", "ventilation_or_power_failed", "power_failure",
            "backup_available", "backup_unavailable", "age_strain_plan_acceptable", "feed_floodwater_contact",
            "animal_escape_route_blocked_by_flood", "structural_damage_observed",
            "floodwater_contacts_energized_building_systems", "electrical_energized", "electrical_water_contact",
            "manufacturer_temperature_limit_exceeded", "road_or_crossing_washed_out", "floodwater_contact",
            "long_term_storage", "cold_store_power_failed", "refrigeration_electrical_water_contact",
            "exposed_drying_or_harvest_product", "cooling_ventilation_unavailable",
            "greenhouse_electrical_water_contact", "orchard_flood_reaches_graft_union", "unsafe_orchard_access",
            "sugarcane_waterlogging_tolerance_override", "critical_load", "stored_seed_or_input_floodwater_contact",
            "grain_floodwater_contact", "processed_food_or_feed_floodwater_contact",
            "regulated_agrochemical_storage_temperature_limit_exceeded", "heat_condition_active",
            "animals_have_shade",
        ]
        for key in bool_keys:
            if key in derived:
                derived[key] = _bool(derived[key])
        if derived.get("crop"):
            derived["crop"] = _slug(derived["crop"])
        if derived.get("phase"):
            derived["phase"] = _slug(derived["phase"])
        if derived.get("commodity"):
            derived["commodity"] = _slug(derived["commodity"])
        if derived.get("irrigation_method"):
            derived["irrigation_method"] = _slug(derived["irrigation_method"])
        if derived.get("tmax_c") is None:
            derived["tmax_c"] = derived.get("air_temp_c")
        if derived.get("active_rain") is None:
            rate = derived.get("rain_rate_mm_h")
            derived["active_rain"] = bool(rate is not None and rate > 0)
        if derived.get("water_supply_ratio") is None and derived.get("irrigation_supply_ratio") is not None:
            derived["water_supply_ratio"] = derived["irrigation_supply_ratio"]
        if derived.get("waterlogging_duration_h") is None and derived.get("waterlogging_duration_d") is not None:
            derived["waterlogging_duration_h"] = derived["waterlogging_duration_d"] * 24.0
        if derived.get("waterlogging_duration_d") is None and derived.get("waterlogging_duration_h") is not None:
            derived["waterlogging_duration_d"] = derived["waterlogging_duration_h"] / 24.0
        if derived.get("wind_speed_kmh") is not None:
            derived["wind_speed_m_s"] = derived["wind_speed_kmh"] / 3.6
        spreads = []
        air = derived.get("air_temp_c")
        surface = derived.get("surface_temp_c")
        dew = derived.get("dew_point_c")
        if air is not None and dew is not None:
            spreads.append(air - dew)
        if surface is not None and dew is not None:
            spreads.append(surface - dew)
        derived["dew_spread_c"] = min(spreads) if spreads else None
        if derived.get("surface_temp_c") is not None and dew is not None and derived["surface_temp_c"] <= dew:
            derived["condensation"] = True
        if derived.get("dr_raw") is None and derived.get("available_water_fraction") is not None:
            fraction = derived.get("raw_fraction") or 0.5
            if fraction > 0:
                derived["dr_raw"] = max(0.0, (1.0 - derived["available_water_fraction"]) / fraction)
                derived["dr_raw_basis"] = "available water converted with RAW fraction p"
        if derived.get("thi") is None:
            thi = _thi(derived.get("air_temp_c"), derived.get("rh_pct"))
            derived["thi"] = None if thi is None else round(thi, 2)
        else:
            derived["thi"] = _num(derived.get("thi"))
        rain = derived.get("rain_24h_mm") or 0
        probability = derived.get("rain_probability_pct") or 0
        rate = derived.get("rain_rate_mm_h") or 0
        derived["heavy_rain_forecast"] = bool(rain >= 20 or probability >= 60 or rate >= 10)
        if derived.get("power_failure") or derived.get("ventilation_or_power_failed") or derived.get("cold_store_power_failed"):
            derived["power_failed"] = True
            derived["ventilation_or_power_failed"] = True
            derived["cold_store_power_failed"] = True
        else:
            derived["power_failed"] = False
        if derived.get("backup_available") is True:
            derived["backup_unavailable"] = False
        elif derived.get("power_failed") and derived.get("backup_unavailable") is None:
            derived["backup_unavailable"] = True
        if derived.get("floodwater_contact"):
            for key in (
                "stored_seed_or_input_floodwater_contact", "grain_floodwater_contact",
                "feed_floodwater_contact", "processed_food_or_feed_floodwater_contact",
                "refrigeration_electrical_water_contact", "electrical_water_contact",
                "greenhouse_electrical_water_contact",
            ):
                derived[key] = True
        # NRC / dairy heat-stress practice: THI hard stops are waived only when
        # active cooling is confirmed. Drinking water alone is not cooling.
        derived["cooling_or_water_maintained"] = derived.get("active_cooling") is True
        if derived.get("hours_above_33_7") is None and derived.get("tmax_c") is not None and derived["tmax_c"] >= 33.7:
            derived["hours_above_33_7"] = 1.0
        requirement = derived.get("cultivar_chill_requirement")
        local_chill = derived.get("local_safe_winter_chill")
        if requirement is not None and local_chill is not None:
            derived["chill_requirement_exceeds_safe_winter_chill"] = requirement > local_chill
        if derived.get("setpoint_deviation_c") is None and derived.get("curing_setpoint_c") is not None and derived.get("air_temp_c") is not None:
            derived["setpoint_deviation_c"] = abs(derived["air_temp_c"] - derived["curing_setpoint_c"])
        if derived.get("product_temperature_deviation_c") is None and derived.get("product_temp_c") is not None and derived.get("setpoint_c") is not None:
            derived["product_temperature_deviation_c"] = abs(derived["product_temp_c"] - derived["setpoint_c"])
        return derived

    def _resolve_phase(self, component_id: str, cfg: Dict[str, Any], derived: Dict[str, Any]) -> None:
        """Map rule/API phase aliases onto catalogue phase ids when needed."""
        phase = derived.get("phase")
        if not phase:
            return
        profiles = cfg.get("profiles") or {}
        crop = derived.get("crop") or ""
        reference = cfg.get("reference_crop")
        if crop and crop in profiles:
            profile_name = crop
        elif "default" in profiles:
            profile_name = "default"
        elif reference and reference in profiles:
            profile_name = reference
        else:
            profile_name = None
        phases = profiles.get(profile_name, {}) if profile_name else {}
        if phase in phases:
            return
        alias = (_PHASE_ALIASES.get(component_id) or {}).get(phase)
        if alias and alias in phases:
            derived["phase"] = alias
            derived["phase_alias_of"] = phase

    def _prepare_component(self, component_id: str, cfg: Dict[str, Any], derived: Dict[str, Any]) -> None:
        if not derived.get("crop") and cfg.get("reference_crop"):
            derived["crop"] = cfg["reference_crop"]
            derived["crop_assumed"] = True
        self._resolve_phase(component_id, cfg, derived)
        limits = cfg["limits"]
        if derived.get("dr_raw_basis") and derived.get("available_water_fraction") is not None:
            fraction = derived.get("raw_fraction") or limits.get("raw_fraction") or 0.5
            if fraction > 0:
                derived["dr_raw"] = max(0.0, (1.0 - derived["available_water_fraction"]) / fraction)
        crop = derived.get("crop")
        wind_table = cfg.get("wind_limits_by_crop") or {}
        generic_wind = self.rules["components"][component_id]["limits"].get("wind_limit_kmh")
        lodging_phases = _LODGING_PHASES.get(component_id) or frozenset()
        phase = derived.get("phase")
        lodging_phase_ok = not lodging_phases or phase in lodging_phases
        # Enforce verified lodging screens only for an explicit crop in a standing phase.
        if (
            crop in wind_table
            and not derived.get("crop_assumed")
            and lodging_phase_ok
        ):
            if limits.get("wind_limit_kmh") == generic_wind:
                limits["wind_limit_kmh"] = wind_table[crop]["wind_kmh"]
                limits["gust_limit_kmh"] = wind_table[crop]["gust_kmh"]
            derived["wind_limit_enforced"] = True
        else:
            derived["wind_limit_enforced"] = False
            if crop in wind_table:
                # Still show the crop-specific ratio screen without the hard stop.
                if limits.get("wind_limit_kmh") == generic_wind:
                    limits["wind_limit_kmh"] = wind_table[crop]["wind_kmh"]
                    limits["gust_limit_kmh"] = wind_table[crop]["gust_kmh"]
        design = derived.get("verified_design_wind_kmh") or limits.get("verified_design_wind_kmh")
        if design:
            wind = derived.get("wind_speed_kmh")
            gust = derived.get("wind_gust_kmh")
            derived["design_wind_exceeded"] = bool((wind is not None and wind >= design) or (gust is not None and gust >= design))
        else:
            derived["design_wind_exceeded"] = False
        critical = {
            "rice": {"panicle_initiation", "flowering"},
            "sugarcane": {"grand_growth"},
        }
        derived["critical_water_phase"] = bool(crop in critical and derived.get("phase") in critical[crop])
        if cfg.get("flood_mode") == "road" and derived.get("moving_floodwater_depth_m") is None and derived.get("flood_depth_m") is not None:
            if derived.get("floodwater_is_moving") is not False:
                derived["moving_floodwater_depth_m"] = derived["flood_depth_m"]
        capacity = derived.get("drainage_capacity_mm_day") or limits.get("drainage_capacity_mm_day")
        inflow = derived.get("forecast_runoff_mm")
        if inflow is None:
            inflow = derived.get("rain_24h_mm")
        if derived.get("inflow_capacity_ratio") is None and capacity and inflow is not None and capacity > 0:
            derived["inflow_capacity_ratio"] = inflow / capacity
        commodity = derived.get("commodity") or crop
        moisture_limit = derived.get("commodity_safe_moisture_limit")
        if moisture_limit is None:
            moisture_limit = (cfg.get("moisture_limits") or {}).get(commodity)
        moisture = derived.get("grain_moisture_pct")
        derived["grain_moisture_above_limit"] = bool(moisture is not None and moisture_limit is not None and moisture > moisture_limit)
        derived["grain_moisture_above_critical"] = bool(moisture is not None and moisture_limit is not None and moisture >= moisture_limit + 2)
        if component_id == "poultry" and derived.get("house_temp_c") is None:
            # Do not invent house dry-bulb from outdoor air (ASABE poultry housing practice).
            derived["house_temp_basis"] = "house temperature not supplied"
        if component_id == "greenhouse" and derived.get("greenhouse_temp_c") is None:
            # Leave blank; greenhouse heat is unavailable until a house reading is entered.
            derived["greenhouse_temp_basis"] = "greenhouse temperature not supplied"
        if derived.get("heat_condition_active") is None:
            if cfg["heat"]["mode"] == "thi":
                derived["heat_condition_active"] = bool(derived.get("thi") is not None and derived["thi"] >= 72)
            elif cfg["heat"]["mode"] == "poultry":
                derived["heat_condition_active"] = bool(derived.get("house_temp_c") is not None and derived["house_temp_c"] >= 30)
            else:
                derived["heat_condition_active"] = bool(derived.get("tmax_c") is not None and derived["tmax_c"] >= 35)

    def _susceptibility(self, cfg: Dict[str, Any], derived: Dict[str, Any]) -> Tuple[Dict[str, float], str, Optional[str], Optional[str]]:
        overall = {hazard: float(cfg["susceptibility"].get(hazard, 0)) for hazard in HAZARDS}
        profiles = cfg.get("profiles") or {}
        crop = derived.get("crop") or ""
        reference = cfg.get("reference_crop")
        if crop and crop in profiles:
            profile_name = crop
            transferred = False
        elif "default" in profiles:
            profile_name = "default"
            transferred = bool(crop and reference and crop != reference and crop not in profiles)
        elif reference and reference in profiles:
            profile_name = reference
            transferred = bool(crop and crop != reference)
        else:
            profile_name = None
            transferred = False
        phase = derived.get("phase")
        if profile_name and phase and phase in profiles.get(profile_name, {}):
            chosen = profiles[profile_name][phase]
            merged = dict(overall)
            merged.update({
                hazard: float(value)
                for hazard, value in chosen["susceptibility"].items()
                if hazard in HAZARDS
            })
            basis = "reference_crop" if transferred else "phase"
            return merged, basis, profile_name, chosen.get("label")
        return overall, "overall", profile_name, None

    def _threshold_status(self, cfg: Dict[str, Any], derived: Dict[str, Any]) -> str:
        mode = cfg["heat"]["mode"]
        crop = derived.get("crop")
        crops = (cfg.get("heat") or {}).get("crops") or {}
        if mode == "crop_phase":
            if crop in crops:
                return "assumed_reference_crop" if derived.get("crop_assumed") else "reference_threshold"
            return "not_transferred"
        if mode == "ambient":
            return "local_climatology_screen"
        return "component_method"

    def _unavailable(self, reading: str, basis: str) -> Tuple[float, Dict[str, Any]]:
        """Missing inputs are unknown, not 'no hazard'."""
        severity, details = self._scored(0.0, 0.0, reading, basis=basis)
        details["available"] = False
        return severity, details

    def _scored(self, stepped: Optional[float], sliding: Optional[float], reading: str, **details: Any) -> Tuple[float, Dict[str, Any]]:
        severity = 0.0 if stepped is None else max(0.0, min(100.0, float(stepped)))
        exposure = severity if sliding is None else max(0.0, min(100.0, float(sliding)))
        details.update({
            "exposure": round(exposure, 2),
            "sliding_severity": round(exposure, 2),
            "exposure_reading": reading,
        })
        return severity, details

    def _hazard_severity(self, hazard: str, derived: Dict[str, Any], cfg: Dict[str, Any], limits: Dict[str, Any]) -> Tuple[float, Dict[str, Any]]:
        if hazard == "Heatwave":
            return self._heat(derived, cfg)
        if hazard == "ExtremeWind":
            if derived.get("wind_speed_kmh") is None:
                return self._unavailable("wind not supplied", "wind speed missing")
            limit = _num(limits.get("wind_limit_kmh"))
            return self._scored(
                ratio_score(derived.get("wind_speed_kmh"), limit),
                sliding_ratio(derived.get("wind_speed_kmh"), limit),
                f"{_fmt(derived.get('wind_speed_kmh'))} km/h of {_fmt(limit)} km/h limit",
                basis="ratio to the component wind screen",
            )
        if hazard == "WindGust":
            if derived.get("wind_gust_kmh") is None:
                return self._unavailable("gust not supplied", "wind gust missing")
            limit = _num(limits.get("gust_limit_kmh"))
            return self._scored(
                ratio_score(derived.get("wind_gust_kmh"), limit),
                sliding_ratio(derived.get("wind_gust_kmh"), limit),
                f"{_fmt(derived.get('wind_gust_kmh'))} km/h of {_fmt(limit)} km/h limit",
                basis="ratio to the component gust screen",
            )
        if hazard == "HeavyRainfall":
            return self._rain(derived, limits)
        if hazard == "Flooding":
            return self._flood(derived, cfg)
        if hazard == "Humidity":
            return self._humidity(derived, cfg)
        if hazard == "DewPoint":
            bands = self._bands("dew_spread_c")
            spread = derived.get("dew_spread_c")
            if spread is None and not derived.get("condensation"):
                return self._unavailable("dew spread not supplied", "dew point or air temperature missing")
            stepped = 100.0 if derived.get("condensation") else _band_score(spread, bands)
            return self._scored(stepped, sliding_band(spread, bands) if not derived.get("condensation") else 100.0,
                                f"dew spread {_fmt(spread)} °C", basis="minimum of air and surface spread")
        if hazard == "DustStorm":
            if derived.get("visibility_m") is None:
                return self._unavailable("visibility not supplied", "visibility missing")
            bands = self._bands("visibility_m")
            return self._scored(_band_score(derived.get("visibility_m"), bands), sliding_band(derived.get("visibility_m"), bands),
                                f"visibility {_fmt(derived.get('visibility_m'))} m", basis="WMO dust and sandstorm visibility")
        if hazard == "SolarRadiation":
            return self._solar(derived)
        if hazard == "Drought":
            return self._drought(derived)
        if hazard == "SoilMoisture":
            dry, wet = self._soil_parts(derived)
            mode = cfg.get("soil_mode", "both")
            if mode == "wet":
                if wet is None:
                    return self._unavailable("soil saturation not supplied", "soil moisture missing")
                score = wet
            elif mode == "dry":
                if dry is None:
                    return self._unavailable("root-zone depletion not supplied", "soil moisture missing")
                score = dry
            else:
                if dry is None and wet is None:
                    return self._unavailable("soil moisture not supplied", "soil moisture missing")
                score = max(value for value in (dry, wet) if value is not None)
            return self._scored(score, score, f"Dr/RAW {_fmt(derived.get('dr_raw'))} · saturation {_fmt(derived.get('soil_saturation_pct'))}%",
                                soil_mode=mode, dry_score=dry, wet_score=wet, basis=derived.get("dr_raw_basis") or "root-zone depletion and saturation")
        if hazard == "WaterSupply":
            if derived.get("water_supply_ratio") is None:
                return self._unavailable("supply ratio not supplied", "water supply missing")
            bands = self._bands("water_supply_ratio")
            return self._scored(_band_score(derived.get("water_supply_ratio"), bands), sliding_band(derived.get("water_supply_ratio"), bands),
                                f"supply/demand {_fmt(derived.get('water_supply_ratio'))}", basis="available supply divided by validated demand")
        if hazard == "NightTemperature":
            crop = derived.get("crop")
            phase = derived.get("phase")
            if crop != "tomato":
                return self._unavailable(
                    "tomato night screen not applied",
                    "night temperature above 20 C is a tomato reproductive screen only",
                )
            if phase and phase not in _TOMATO_NIGHT_PHASES:
                return self._unavailable(
                    f"night screen not used in {phase}",
                    "tomato night screen applies in flowering and fruiting phases",
                )
            if derived.get("tmin_c") is None:
                return self._unavailable("night temperature not supplied", "tmin missing")
            bands = self._bands("night_temp_c")
            return self._scored(_band_score(derived.get("tmin_c"), bands), sliding_band(derived.get("tmin_c"), bands),
                                f"night {_fmt(derived.get('tmin_c'))} °C", basis="tomato night temperature above 20 C reproductive screen")
        if hazard == "LeafWetness":
            return self._leaf_wetness(derived)
        if hazard == "PowerFailure":
            if derived.get("power_failed") is None and derived.get("power_failure") is None and derived.get("ventilation_or_power_failed") is None:
                return self._unavailable("power state not supplied", "power failure flag missing")
            score = 100.0 if derived.get("power_failed") else 0.0
            return self._scored(score, score, "power or ventilation failed" if score else "power available", basis="operational power state")
        if hazard == "SoilMoistureDry":
            dry, _wet = self._soil_parts(derived)
            if dry is None:
                return self._unavailable("root-zone depletion not supplied", "soil moisture missing")
            return self._scored(dry, dry, f"Dr/RAW {_fmt(derived.get('dr_raw'))}", basis="dry root-zone depletion")
        if hazard == "SoilMoistureWet":
            _dry, wet = self._soil_parts(derived)
            if wet is None:
                return self._unavailable("soil saturation not supplied", "soil moisture missing")
            return self._scored(wet, wet, f"saturation {_fmt(derived.get('soil_saturation_pct'))}%", basis="wet root-zone saturation")
        return self._scored(0.0, 0.0, "—", basis="unknown hazard")

    def _heat(self, derived: Dict[str, Any], cfg: Dict[str, Any]) -> Tuple[float, Dict[str, Any]]:
        if derived.get("crop") == "tobacco" and derived.get("phase") == "curing" and derived.get("setpoint_deviation_c") is not None:
            bands = self._bands("setpoint_deviation_c")
            value = derived["setpoint_deviation_c"]
            return self._scored(_band_score(value, bands), sliding_band(value, bands), f"curing deviation {_fmt(value)} °C", basis="tobacco curing setpoint deviation")
        mode = cfg["heat"]["mode"]
        if mode == "thi":
            value = derived.get("thi")
            if value is None:
                return self._unavailable("THI not supplied", "air temperature or humidity missing")
            bands = self._bands("thi")
            return self._scored(_band_score(value, bands), sliding_band(value, bands), f"THI {_fmt(value)}", basis="temperature-humidity index")
        if mode == "poultry":
            value = derived.get("house_temp_c")
            if value is None:
                return self._unavailable("house temperature not supplied", "poultry house dry-bulb missing")
            bands = self._bands("poultry_temp_c")
            reading = f"house {_fmt(value)} °C"
            if derived.get("house_temp_basis"):
                reading = f"{reading} · {derived['house_temp_basis']}"
            return self._scored(_band_score(value, bands), sliding_band(value, bands), reading, basis="poultry house temperature")
        if mode == "greenhouse":
            value = derived.get("greenhouse_temp_c")
            if value is None:
                return self._unavailable("greenhouse temperature not supplied", "greenhouse air temperature missing")
            spec = cfg["heat"]
            score = _heat_function(value, spec.get("t_on"), spec.get("t_crit"))
            return self._scored(score, score, f"greenhouse {_fmt(value)} °C", basis="ventilation onset to high-heat critical")
        if mode == "storage":
            value = derived.get("tmax_c")
            if value is None:
                return self._unavailable("storage air temperature not supplied", "air temperature missing")
            bands = self._bands("storage_temp_c")
            return self._scored(_band_score(value, bands), sliding_band(value, bands), f"storage air {_fmt(value)} °C", basis="warm-storage heat screen")
        crop = derived.get("crop")
        crops = (cfg.get("heat") or {}).get("crops") or {}
        if mode == "crop_phase" and crop in crops:
            value = derived.get("tmax_c")
            if value is None:
                return self._unavailable("maximum temperature not supplied", "tmax missing")
            chosen = crops[crop]
            phase_spec = (chosen.get("phases") or {}).get(derived.get("phase") or "", chosen.get("default") or {})
            if derived.get("phase") not in (chosen.get("phases") or {}):
                phase_spec = chosen.get("default") or phase_spec
            score = _heat_function(value, phase_spec.get("t_on"), phase_spec.get("t_crit"))
            return self._scored(score, score, f"Tmax {_fmt(value)} °C · onset {phase_spec.get('t_on')} · critical {phase_spec.get('t_crit')}",
                                basis="crop and phase cardinal temperature")
        value = derived.get("tmax_c")
        if value is None:
            return self._unavailable("maximum temperature not supplied", "tmax missing")
        bands = self._bands("ambient_temp_c")
        return self._scored(_band_score(value, bands), sliding_band(value, bands), f"Tmax {_fmt(value)} °C",
                            basis="local climatology screen; crop cardinal thresholds were not transferred")

    def _rain(self, derived: Dict[str, Any], limits: Dict[str, Any]) -> Tuple[float, Dict[str, Any]]:
        if derived.get("rain_24h_mm") is None and derived.get("rain_rate_mm_h") is None:
            return self._unavailable("rainfall not supplied", "rain inputs missing")
        daily_bands = self._bands("rain_24h_mm")
        daily = _band_score(derived.get("rain_24h_mm"), daily_bands)
        rate = derived.get("rain_rate_mm_h")
        rate_score = None
        if rate is not None:
            if rate < 5:
                rate_score = 0.0
            elif rate < 10:
                rate_score = 25.0
            elif rate < 20:
                rate_score = 50.0
            elif rate < 40:
                rate_score = 75.0
            else:
                rate_score = 100.0
        capacity = _num(limits.get("drainage_capacity_mm_day")) or derived.get("drainage_capacity_mm_day")
        ratio = ratio_score(derived.get("rain_24h_mm"), capacity) if capacity else None
        candidates = [value for value in (daily, rate_score, ratio) if value is not None]
        score = max(candidates) if candidates else 0.0
        sliding = _peak([
            sliding_band(derived.get("rain_24h_mm"), daily_bands),
            sliding_ratio(derived.get("rain_24h_mm"), capacity) if capacity else None,
            continuous_span(rate, 0, 40),
        ])
        return self._scored(score, sliding, f"{_fmt(derived.get('rain_24h_mm'))} mm/24h · {_fmt(rate)} mm/h", basis="daily rainfall fallback, rate, and hydraulic ratio")

    def _flood(self, derived: Dict[str, Any], cfg: Dict[str, Any]) -> Tuple[float, Dict[str, Any]]:
        mode = cfg.get("flood_mode", "waterlogging")
        hour_bands = self._bands("waterlogging_h")
        depth_bands = self._bands("flood_depth_m")
        road_bands = self._bands("road_flood_depth_m")
        crop = derived.get("crop")
        scores = []
        basis = "waterlogging duration"
        if mode == "high_water" and crop == "rice" and not derived.get("uncontrolled_submergence"):
            return self._scored(0.0, 0.0, "normal paddy ponding is not scored as flooding", basis="rice ponding excluded")
        if mode == "high_water" and crop == "rice":
            days = derived.get("waterlogging_duration_d")
            if days is None:
                return self._unavailable("submergence duration not supplied", "rice waterlogging duration missing")
            if days <= 0:
                score = 0.0
            elif days < 7:
                score = 25.0
            elif days < 14:
                score = 50.0
            elif days < 20:
                score = 75.0
            else:
                score = 100.0
            return self._scored(score, score, f"uncontrolled submergence {_fmt(days)} d", basis="rice submergence screen; variety tolerance overrides it")
        if mode == "high_water" and crop == "sugarcane":
            days = derived.get("waterlogging_duration_d")
            if days is None:
                return self._unavailable("waterlogging duration not supplied", "sugarcane waterlogging duration missing")
            if days <= 0:
                score = 0.0
            elif days <= 7:
                score = 25.0
            elif days <= 14:
                score = 50.0
            else:
                score = 100.0
            return self._scored(score, score, f"sugarcane waterlogging {_fmt(days)} d", basis="14-day shallow-water screen")
        if mode == "road":
            depth = derived.get("moving_floodwater_depth_m")
            if depth is None:
                return self._unavailable("road flood depth not supplied", "moving floodwater depth missing")
            return self._scored(_band_score(depth, road_bands), sliding_band(depth, road_bands), f"moving water {_fmt(depth)} m", basis="road flood depth")
        hours = derived.get("waterlogging_duration_h")
        if hours is not None:
            scores.append(_band_score(hours, hour_bands))
        depth = derived.get("flood_depth_m")
        if depth is not None and mode in {"infrastructure", "waterlogging"}:
            scores.append(_band_score(depth, depth_bands))
            basis = "duration and flood depth"
        values = [value for value in scores if value is not None]
        if not values and hours is None and depth is None:
            return self._unavailable("flooding inputs not supplied", "waterlogging duration and flood depth missing")
        score = max(values) if values else 0.0
        sliding = _peak([sliding_band(hours, hour_bands), sliding_band(depth, depth_bands)])
        return self._scored(score, sliding, f"waterlogging {_fmt(hours)} h · depth {_fmt(depth)} m", basis=basis)

    def _humidity(self, derived: Dict[str, Any], cfg: Dict[str, Any]) -> Tuple[float, Dict[str, Any]]:
        mode = cfg.get("humidity_mode", "disease")
        rh = derived.get("rh_pct")
        if rh is None:
            return self._unavailable("humidity not supplied", "relative humidity missing")
        if mode == "storage":
            bands = self._bands("storage_rh_pct")
        elif mode == "poultry":
            bands = self._bands("poultry_rh_pct")
        else:
            bands = self._bands("disease_rh_pct")
        score = _band_score(rh, bands)
        if mode == "disease" and rh is not None and rh >= 90:
            hours = derived.get("rh_hours_above_90")
            if hours is None or hours >= 6:
                score = 100.0 if hours is not None and hours >= 10 else 75.0
            else:
                score = 50.0
        return self._scored(score, sliding_band(rh, bands), f"{_fmt(rh)}% RH", basis=f"{mode} humidity screen")

    def _solar(self, derived: Dict[str, Any]) -> Tuple[float, Dict[str, Any]]:
        # Prefer fetched daily solar (MJ/m²). UV is only a fallback when solar is missing.
        if derived.get("solar_mj_m2_day") is not None:
            bands = self._bands("solar_mj_m2_day")
            value = derived["solar_mj_m2_day"]
            return self._scored(_band_score(value, bands), sliding_band(value, bands), f"{_fmt(value)} MJ/m²/day", basis="model daily-solar screen")
        uv = derived.get("uv_index")
        if uv is None:
            return self._unavailable("solar radiation not supplied", "solar and UV missing")
        if uv < 6:
            score = 0.0
        elif uv < 8:
            score = 25.0
        elif uv < 11:
            score = 50.0
        else:
            score = 75.0
        return self._scored(score, score, f"UV {_fmt(uv)} used as a low-confidence proxy", basis="UV proxy because daily solar was not supplied")

    def _drought(self, derived: Dict[str, Any]) -> Tuple[float, Dict[str, Any]]:
        values = [value for value in (derived.get("spi"), derived.get("spei")) if value is not None]
        index = min(values) if values else None
        if index is None:
            # Missing indexes are unknown, not "no drought". Severity stays 0 for catalogue
            # math, but compounds can waive Drought when a water-stress substitute is present.
            severity, details = self._scored(
                0.0,
                0.0,
                "SPI/SPEI not supplied",
                basis="drought indexes unavailable",
            )
            details["available"] = False
            return severity, details
        if index > -0.5:
            score = 0.0
        elif index > -1.0:
            score = 25.0
        elif index > -1.5:
            score = 50.0
        elif index > -2.0:
            score = 75.0
        else:
            score = 100.0
        severity, details = self._scored(
            score,
            score,
            f"SPI {_fmt(derived.get('spi'))} · SPEI {_fmt(derived.get('spei'))}",
            basis="more severe of SPI and SPEI",
        )
        details["available"] = True
        return severity, details

    def _compound_triggered(
        self,
        names: List[str],
        severities: Dict[str, float],
        unavailable: set[str],
        min_severity: float,
    ) -> bool:
        """True when every required hazard clears the gate.

        Unavailable hazards block the compound. Missing SPI/SPEI therefore cannot
        produce a 'meteorological drought' compound from soil or supply alone.
        """
        if any(hazard in unavailable for hazard in names):
            return False
        if not names:
            return False
        return all(float(severities.get(hazard, 0.0)) >= min_severity for hazard in names)

    def _soil_parts(self, derived: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
        dry = _band_score(derived.get("dr_raw"), self._bands("dr_raw"))
        wet = _band_score(derived.get("soil_saturation_pct"), self._bands("soil_saturation_pct"))
        return dry, wet

    def _leaf_wetness(self, derived: Dict[str, Any]) -> Tuple[float, Dict[str, Any]]:
        if derived.get("leaf_wetness_hours") is not None:
            bands = self._bands("leaf_wetness_h")
            value = derived["leaf_wetness_hours"]
            return self._scored(_band_score(value, bands), sliding_band(value, bands), f"leaf wetness {_fmt(value)} h", basis="leaf-wetness duration")
        rh = derived.get("rh_pct")
        spread = derived.get("dew_spread_c")
        if rh is None and spread is None:
            return self._unavailable("leaf wetness not supplied", "leaf wetness hours, humidity, and dew spread missing")
        if (rh is not None and rh >= 90) or (spread is not None and spread <= 1):
            score = 75.0
        elif (rh is not None and rh >= 80) or (spread is not None and spread <= 2):
            score = 50.0
        elif (rh is not None and rh >= 70) or (spread is not None and spread <= 3):
            score = 25.0
        else:
            score = 0.0
        return self._scored(score, score, f"RH {_fmt(rh)}% · dew spread {_fmt(spread)} °C", basis="leaf wetness inferred from humidity and dew spread")

    def _condition(self, condition: List[Any], derived: Dict[str, Any], limits: Dict[str, Any]) -> bool:
        if len(condition) == 2:
            variable, expected = condition
            actual = derived.get(variable)
            expected_bool = _bool(expected)
            actual_bool = _bool(actual)
            if expected_bool is not None and actual_bool is not None:
                return actual_bool == expected_bool
            return actual == expected
        variable, op, rhs = condition
        actual = derived.get(variable)
        if isinstance(op, str) and op.endswith("limit"):
            return _compare(actual, op.replace("limit", ""), limits.get(rhs))
        if op == "==" and isinstance(rhs, str):
            return _slug(actual) == _slug(rhs) if not isinstance(actual, bool) else actual == _bool(rhs)
        # Shade/UV supplements use != true; missing checkbox means shade is not confirmed.
        if op == "!=":
            expected_bool = _bool(rhs)
            if expected_bool is not None:
                actual_bool = _bool(actual)
                if actual is None or actual == "":
                    return expected_bool is True
                if actual_bool is not None:
                    return actual_bool != expected_bool
        return _compare(actual, op, rhs)

    def _eval_context_rule(self, rule: Dict[str, Any], derived: Dict[str, Any], limits: Dict[str, Any]) -> bool:
        when = rule.get("when", {})
        if "all" in when:
            return all(self._condition(condition, derived, limits) for condition in when["all"])
        if "any" in when:
            return any(self._condition(condition, derived, limits) for condition in when["any"])
        return False

    def _eval_hard_limits(self, cfg: Dict[str, Any], derived: Dict[str, Any]) -> List[Dict[str, Any]]:
        events = []
        limits = cfg["limits"]
        for rule in cfg.get("hard_limit_rules", []):
            actual = derived.get(rule["variable"])
            limit = limits.get(rule["limit_key"])
            if actual is None or limit is None:
                continue
            if _compare(actual, rule["op"], limit):
                decision = _canon(rule["decision"])
                events.append({
                    "rule_id": f"{rule['variable']}:{rule['limit_key']}",
                    "decision": decision,
                    "hard_stop": decision == CRITICAL,
                    "reason": rule["reason"],
                    "action": rule["reason"],
                    "variable": rule["variable"],
                    "value": actual,
                    "operator": rule["op"],
                    "limit": limit,
                })
        return events

    def _forecast_use(self, derived: Dict[str, Any], issue_time: Optional[str]) -> str:
        forecast_time = derived.get("forecast_time") or derived.get("timestamp")
        if not forecast_time or not issue_time:
            return "UNSPECIFIED"
        try:
            issued = datetime.fromisoformat(str(issue_time).replace("Z", "+00:00"))
            forecast = datetime.fromisoformat(str(forecast_time).replace("Z", "+00:00"))
            hours = (forecast - issued).total_seconds() / 3600
        except Exception:
            return "UNSPECIFIED"
        if hours <= 72:
            return "OPERATIONAL_0_72H"
        if hours <= 168:
            return "PLANNING_DAY_4_7"
        if hours <= 360:
            return "OUTLOOK_DAY_8_15"
        return "SEASONAL_OUTLOOK"

    def _confidence(self, basis: str, status: str) -> str:
        if basis == "phase" and status in {"reference_threshold", "component_method"}:
            return "high"
        if status == "assumed_reference_crop":
            return "assumed_reference"
        if basis == "reference_crop" or status == "not_transferred":
            return "reference_screen"
        if basis == "overall":
            return "overall_group"
        return "model_screen"

    def evaluate_component(self, component_id: str, row: Dict[str, Any], context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if component_id not in self.components:
            raise KeyError(component_id)
        cfg = deepcopy(self.components[component_id])
        merged = dict(context or {})
        merged.update(row)
        derived = self._derive(merged)
        self._prepare_component(component_id, cfg, derived)
        limits = cfg["limits"]
        susceptibility, basis, profile_name, phase_label = self._susceptibility(cfg, derived)
        status = self._threshold_status(cfg, derived)
        companions = set(cfg.get("companions") or [])
        hazard_names = list(HAZARDS)
        for companion in ("WaterSupply", "NightTemperature", "LeafWetness", "PowerFailure"):
            if companion in companions:
                hazard_names.append(companion)
        internal = ["SoilMoistureDry", "SoilMoistureWet"]

        hazard_results = {}
        effective_risks = {}
        severities = {}
        unavailable: set[str] = set()
        for hazard in hazard_names + internal:
            severity, details = self._hazard_severity(hazard, derived, cfg, limits)
            if details.get("available") is False:
                unavailable.add(hazard)
            if hazard == "WaterSupply":
                score_s = susceptibility.get("Drought", 0.0)
            elif hazard in {"NightTemperature", "PowerFailure"}:
                score_s = susceptibility.get("Heatwave", 0.0)
            elif hazard == "LeafWetness":
                score_s = susceptibility.get("Humidity", 0.0)
            elif hazard in {"SoilMoistureDry", "SoilMoistureWet"}:
                score_s = susceptibility.get("SoilMoisture", 0.0)
            else:
                score_s = susceptibility.get(hazard, 0.0)
            risk = score_s * severity / 100.0
            sliding = float(details.get("sliding_severity", 0))
            severities[hazard] = severity
            effective_risks[hazard] = risk
            if hazard in internal:
                continue
            hazard_results[hazard] = {
                "severity": round(severity, 2),
                "susceptibility": round(score_s, 2),
                "single_risk": round(risk, 2),
                "effective_risk": round(risk, 2),
                "decision": decision_from_score(risk),
                "exposure": details.get("exposure", 0),
                "exposure_reading": details.get("exposure_reading", ""),
                "sliding_severity": round(sliding, 2),
                "display_risk": round(min(100.0, score_s * sliding / 100.0), 2),
                "catalogue": hazard in HAZARDS,
                "available": details.get("available", True),
                "details": details,
            }

        compounds = []
        for rule in cfg.get("compound_rules", []):
            names = rule["hazards"]
            min_sev = float(rule.get("min_hazard_severity", 25))
            trigger = self._compound_triggered(names, severities, unavailable, min_sev)
            lam = float(self.lambdas[rule["interaction"]])
            if trigger and rule.get("score_mode") == "thi_override" and derived.get("thi") is not None:
                cscore = effective_risks.get("Heatwave", 0.0)
            elif trigger:
                scored_names = [hazard for hazard in names if hazard not in unavailable]
                cscore = self._compound_score(scored_names or names, effective_risks, lam, rule.get("dedupe_groups"))
            else:
                cscore = 0.0
            compounds.append({
                "rule_id": rule["id"], "hazards": names, "interaction": rule["interaction"], "lambda": lam,
                "triggered": trigger, "score": round(cscore, 2), "decision": decision_from_score(cscore),
                "mechanism": rule["mechanism"], "hazard_severities": [severities.get(hazard, 0.0) for hazard in names],
            })

        directives = self._eval_hard_limits(cfg, derived)
        if derived.get("wind_limit_enforced"):
            wind_limit = limits.get("wind_limit_kmh")
            gust_limit = limits.get("gust_limit_kmh")
            if derived.get("wind_speed_kmh") is not None and wind_limit is not None and derived["wind_speed_kmh"] >= wind_limit:
                crop = derived.get("crop") or "crop"
                directives.append({
                    "rule_id": "WIND-LIMIT", "decision": CRITICAL, "hard_stop": True,
                    "action": (
                        f"Stop work in the standing {crop}. Wind is {_fmt(derived['wind_speed_kmh'])} km/h, "
                        f"at or above the lodging limit of {_fmt(wind_limit)} km/h. "
                        "Stay out until the wind drops, then check for lodging before anyone goes back in."
                    ),
                    "reason": "Lodging wind reached.", "variable": "wind_speed_kmh",
                    "value": derived["wind_speed_kmh"], "operator": ">=", "limit": wind_limit,
                })
            if derived.get("wind_gust_kmh") is not None and gust_limit is not None and derived["wind_gust_kmh"] >= gust_limit:
                crop = derived.get("crop") or "crop"
                directives.append({
                    "rule_id": "GUST-LIMIT", "decision": CRITICAL, "hard_stop": True,
                    "action": (
                        f"Stop work in the standing {crop}. Gusts are {_fmt(derived['wind_gust_kmh'])} km/h, "
                        f"at or above the gust limit of {_fmt(gust_limit)} km/h. Stay out until the gusts ease."
                    ),
                    "reason": "Damaging gust reached.", "variable": "wind_gust_kmh",
                    "value": derived["wind_gust_kmh"], "operator": ">=", "limit": gust_limit,
                })
        context_events = []
        worker_safety_events = []
        for rule in cfg.get("context_rules", []):
            if not self._eval_context_rule(rule, derived, limits):
                continue
            decision = _canon(rule["decision"])
            hard = bool(rule.get("hard_stop")) or decision == CRITICAL
            event = {"rule_id": rule["id"], "decision": decision, "hard_stop": hard, "action": rule["action"], "reason": rule["action"]}
            context_events.append(event)
            rule_id = str(rule.get("id") or "")
            if rule_id.startswith(_WORKER_RULE_PREFIXES):
                # WHO UV worker advice stays visible but does not raise the crop score.
                worker_safety_events.append(event)
                continue
            directives.append(event)

        catalogue_weight = sum(susceptibility.values())
        background = (sum(susceptibility[hazard] * hazard_results[hazard]["severity"] for hazard in HAZARDS) / catalogue_weight) if catalogue_weight else 0.0
        # Controlling uses catalogue hazards plus any companions declared for this component
        # (NightTemperature, WaterSupply, LeafWetness, PowerFailure). SoilMoistureDry/Wet stay
        # internal and already feed the catalogue SoilMoisture score.
        single_max = max((effective_risks[hazard] for hazard in hazard_names), default=0.0)
        compound_max = max((item["score"] for item in compounds if item["triggered"]), default=0.0)
        control = max(single_max, compound_max)
        composite = self.comp_weights["controlling"] * control + self.comp_weights["background"] * background
        numeric = max(control, composite)
        hard_stop = any(event.get("hard_stop") for event in directives)
        if hard_stop:
            final_score = 100.0
            final_decision = CRITICAL
        else:
            final_score = numeric
            final_decision = decision_from_score(final_score)
            top_rank = _decision_rank(final_decision)
            top_events: List[Dict[str, Any]] = []
            for event in directives:
                rank = _decision_rank(event.get("decision"))
                if rank > top_rank:
                    top_rank = rank
                    top_events = [event]
                elif rank == top_rank and rank > _decision_rank(decision_from_score(numeric)):
                    top_events.append(event)
            if top_rank > _decision_rank(decision_from_score(numeric)):
                final_score = max(final_score, _RANK_SCORE.get(top_rank, final_score))
                final_decision = decision_from_score(final_score)

        if single_max <= 0 and compound_max <= 0 and not hard_stop:
            primary = {"type": "none", "name": "", "score": 0.0}
        else:
            primary = {
                "type": "single",
                "name": max(hazard_names, key=lambda hazard: effective_risks.get(hazard, 0.0)),
                "score": round(single_max, 2),
            }
            if compound_max >= primary["score"]:
                best = max((item for item in compounds if item["triggered"]), key=lambda item: item["score"], default=None)
                if best:
                    primary = {"type": "compound", "name": best["rule_id"], "score": best["score"], "mechanism": best["mechanism"]}
        if hard_stop:
            stop = next(event for event in directives if event.get("hard_stop"))
            primary = {"type": "hard_stop", "name": stop["rule_id"], "score": 100, "action": stop.get("action")}
        elif primary.get("type") != "none":
            numeric_rank = _decision_rank(decision_from_score(numeric))
            raising = [event for event in directives if _decision_rank(event.get("decision")) > numeric_rank]
            if raising:
                best = max(raising, key=lambda event: _decision_rank(event.get("decision")))
                primary = {"type": "direct_rule", "name": best["rule_id"], "score": round(final_score, 2), "action": best.get("action")}

        action = self._action(final_decision, primary, directives, hard_stop, numeric)
        catalogue_unavailable = [name for name in HAZARDS if name in unavailable]
        inputs_complete = len(catalogue_unavailable) == 0
        confidence = self._confidence(basis, status)
        if not inputs_complete and confidence == "high":
            confidence = "model_screen"
        if not inputs_complete and final_decision == NORMAL and not hard_stop and final_score < 20:
            # Incomplete weather must not read as a verified calm day.
            action = (
                "Inputs are incomplete. Enter the missing weather and farm readings before treating this as a normal day. "
                + (action or "")
            ).strip()
        return {
            "component_id": component_id,
            "component_name": cfg["name"],
            "forecast_time": derived.get("forecast_time") or derived.get("timestamp"),
            "forecast_use": self._forecast_use(derived, (context or {}).get("issue_time") or derived.get("issue_time")),
            "hazards": hazard_results,
            "context_modifiers": [],
            "compound_rules": compounds,
            "context_events": context_events,
            "worker_safety_events": worker_safety_events,
            "special_rules": [],
            "hard_stop_events": [event for event in directives if event.get("hard_stop") or _decision_rank(event.get("decision")) >= 2],
            "background_score": round(background, 2),
            "controlling_score": round(control, 2),
            "composite_score": round(composite, 2),
            "final_score": round(final_score, 2),
            "final_decision": final_decision,
            "primary_trigger": primary,
            "recommended_action": action,
            "derived": {
                "tmax_c": derived.get("tmax_c"),
                "tmin_c": derived.get("tmin_c"),
                "thi": derived.get("thi"),
                "dew_spread_c": None if derived.get("dew_spread_c") is None else round(derived["dew_spread_c"], 2),
                "dr_raw": None if derived.get("dr_raw") is None else round(derived["dr_raw"], 3),
                "dr_raw_basis": derived.get("dr_raw_basis"),
                "active_rain": derived.get("active_rain"),
                "power_failed": derived.get("power_failed"),
                "crop": derived.get("crop"),
                "crop_assumed": bool(derived.get("crop_assumed")),
                "phase": derived.get("phase"),
                "phase_label": phase_label,
                "profile": profile_name,
            },
            "assessment": {
                "susceptibility_basis": basis,
                "threshold_status": status,
                "confidence": confidence,
                "phase_label": phase_label,
                "profile": profile_name,
                "crop": derived.get("crop"),
                "crop_assumed": bool(derived.get("crop_assumed")),
                "drought_indexes_available": "Drought" not in unavailable,
                "inputs_complete": inputs_complete,
                "unavailable_hazards": catalogue_unavailable,
                "phase_resolved_from": derived.get("phase_alias_of"),
            },
            "threshold_provenance": cfg.get("limit_provenance", {}),
        }

    def _compound_score(self, hazards: List[str], risks: Dict[str, float], lam: float, dedupe_groups: Optional[List[List[str]]]) -> float:
        used = set()
        values = []
        for group in dedupe_groups or []:
            present = [hazard for hazard in group if hazard in hazards]
            if len(present) >= 2:
                values.append(max(risks.get(hazard, 0.0) for hazard in present))
                used.update(present)
        for hazard in hazards:
            if hazard not in used:
                values.append(risks.get(hazard, 0.0))
        values = sorted(values, reverse=True)
        if not values:
            return 0.0
        secondary = values[1:]
        mean_secondary = sum(secondary) / len(secondary) if secondary else 0.0
        return min(100.0, values[0] + lam * mean_secondary)

    def _action(self, decision: str, primary: Dict[str, Any], directives: List[Dict[str, Any]], hard_stop: bool, numeric: float) -> str:
        if hard_stop:
            texts = [event.get("action") or event.get("reason") or "" for event in directives if event.get("hard_stop")]
            return "; ".join(dict.fromkeys(text for text in texts if text))
        rank = _decision_rank(decision)
        matched = [
            event.get("action") or ""
            for event in directives
            if _decision_rank(event.get("decision")) == rank and event.get("action")
        ]
        joined = "; ".join(dict.fromkeys(text for text in matched if text))
        if joined:
            return joined
        prefix = {
            NORMAL: "Continue normal work.",
            MONITOR: "Keep watching, and recheck the forecast before the next operation.",
            CAUTION: "Get ready to act, and review the operation before you continue.",
            RESTRICT: "Limit the operation. Continue only after the needed controls are in place and you have checked again.",
            CRITICAL: "Stop the affected work. Do not resume until the crop, animals, or facility has been checked.",
        }[decision]
        if primary.get("type") == "compound":
            detail = primary.get("mechanism") or "Several hazards are acting together."
            return f"{prefix} {detail}"
        if primary.get("type") == "direct_rule":
            return primary.get("action") or prefix
        if primary.get("type") == "none" or not primary.get("name") or float(primary.get("score") or 0) <= 0:
            return prefix
        label = HAZARD_LABEL.get(primary.get("name"), str(primary.get("name")).replace("_", " ").lower())
        return f"{prefix} The main driver is {label}."

    def evaluate_all_components(self, row: Dict[str, Any], context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        results = [self.evaluate_component(cid, row, context) for cid in self.components]
        ranked = sorted(results, key=lambda item: item["final_score"], reverse=True)
        return {
            "forecast_time": row.get("forecast_time") or row.get("timestamp"),
            "overall_site_decision": ranked[0]["final_decision"] if ranked else NORMAL,
            "overall_site_score": ranked[0]["final_score"] if ranked else 0,
            "controlling_component": ranked[0]["component_name"] if ranked else None,
            "components": results,
        }

    def evaluate_forecast_rows(self, rows: Iterable[Dict[str, Any]], context: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        return [self.evaluate_all_components(dict(row), context) for row in rows]


def load_csv(path: str | Path) -> List[Dict[str, Any]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def load_json(path: str | Path) -> Dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def save_json(obj: Any, path: str | Path) -> None:
    with Path(path).open("w", encoding="utf-8") as handle:
        json.dump(obj, handle, indent=2, ensure_ascii=False)
