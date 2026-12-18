#!/usr/bin/env python3
"""Build catalogue_susceptibility.json and rules.yaml from the agriculture documents.

The susceptibility matrices are parsed from the verified catalogue text extracted
beside this package. Rule text is the v1 methodology, encoded component by component.
Run this file again after editing the encoded rules.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
CATALOGUE_DOCX = ROOT.parent / "agridecision" / "Agriculture_Climate_Hazard_Susceptibility_Catalogue_Verified_v2.docx"

HAZARDS = [
    "Heatwave", "ExtremeWind", "WindGust", "HeavyRainfall", "Flooding",
    "Humidity", "DewPoint", "DustStorm", "SolarRadiation", "Drought",
    "SoilMoisture",
]
HAZARD_LABELS = {
    "Heatwave": "Heatwave",
    "Extreme Wind": "ExtremeWind",
    "Wind Gust": "WindGust",
    "Heavy Rainfall": "HeavyRainfall",
    "Flooding": "Flooding",
    "Humidity": "Humidity",
    "Dew Point": "DewPoint",
    "Dust Storm": "DustStorm",
    "Solar Radiation": "SolarRadiation",
    "Drought": "Drought",
    "Soil Moisture": "SoilMoisture",
}

TITLES = {
    "Cool-Season Cereals & Field Crops": "cool_cereals",
    "Warm-Season Cereals": "warm_cereals",
    "High-Water-Requirement Crops": "high_water",
    "Vegetables & Short-Cycle Horticultural Crops": "vegetables",
    "Pulses, Legumes & Oilseeds": "pulses",
    "Fiber & Industrial Crops": "fiber",
    "Fruit & Orchard Crops": "fruit",
    "Irrigation Systems": "irrigation",
    "Agricultural Water Sources": "water_sources",
    "Farm Drainage Systems": "drainage",
    "Agricultural Soil and Land": "soil",
    "Livestock Production": "livestock",
    "Poultry Production": "poultry",
    "Animal Housing & Feed Systems": "animal_housing",
    "Farm Buildings & Structures": "farm_buildings",
    "Farm Machinery & Equipment": "machinery",
    "Farm Roads & Access Infrastructure": "farm_roads",
    "Farm Electricity & Power Systems": "electricity",
    "Seed & Agricultural Input Storage": "seed_storage",
    "Crop/Grain Storage": "grain_storage",
    "Cold Storage & Refrigeration": "cold_storage",
    "Post-Harvest Processing": "post_harvest",
    "Greenhouse & Protected Cultivation Systems": "greenhouse",
}

EXPECTED_OVERALL = {
    "cool_cereals": [80, 40, 45, 65, 55, 55, 35, 35, 25, 85, 85],
    "warm_cereals": [75, 60, 70, 60, 65, 45, 30, 40, 25, 85, 80],
    "high_water": [75, 50, 55, 45, 50, 40, 25, 30, 30, 90, 90],
    "vegetables": [80, 45, 55, 70, 80, 65, 50, 45, 40, 80, 85],
    "pulses": [85, 35, 40, 70, 75, 60, 40, 35, 30, 80, 80],
    "fiber": [80, 45, 55, 75, 85, 60, 40, 50, 40, 75, 80],
    "fruit": [80, 65, 70, 70, 75, 60, 45, 55, 60, 80, 75],
    "irrigation": [55, 40, 45, 55, 85, 20, 15, 55, 40, 90, 70],
    "water_sources": [60, 15, 15, 50, 75, 10, 5, 55, 40, 100, 60],
    "drainage": [15, 20, 20, 95, 100, 10, 10, 40, 10, 25, 65],
    "soil": [50, 70, 55, 95, 95, 25, 10, 80, 35, 90, 100],
    "livestock": [90, 30, 30, 45, 75, 80, 55, 50, 60, 85, 45],
    "poultry": [95, 30, 30, 40, 60, 75, 50, 55, 35, 65, 15],
    "animal_housing": [80, 70, 70, 70, 85, 80, 60, 60, 45, 80, 55],
    "farm_buildings": [40, 85, 85, 70, 80, 45, 30, 40, 40, 30, 55],
    "machinery": [55, 35, 40, 80, 85, 40, 35, 75, 30, 30, 85],
    "farm_roads": [50, 30, 30, 90, 95, 20, 15, 55, 35, 35, 80],
    "electricity": [75, 70, 75, 60, 85, 50, 50, 65, 40, 55, 35],
    "seed_storage": [75, 40, 45, 65, 90, 90, 75, 45, 30, 15, 20],
    "grain_storage": [70, 45, 50, 70, 90, 95, 80, 50, 30, 20, 25],
    "cold_storage": [90, 45, 50, 55, 90, 75, 70, 65, 50, 55, 25],
    "post_harvest": [70, 40, 45, 80, 90, 85, 70, 65, 60, 45, 30],
    "greenhouse": [90, 85, 90, 70, 75, 80, 80, 70, 65, 60, 35],
}


def slug(value: str) -> str:
    text = value.lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return text


def _title_id(line: str) -> str | None:
    match = re.match(r"^\d+\.\s+(.*)$", line.strip())
    if not match:
        return None
    title = re.split(r"\s{2,}|\(", match.group(1).strip())[0].strip()
    return TITLES.get(title)


def _profile_name(line: str) -> str:
    name = line.split(":", 1)[-1].strip().lower()
    if "sugarcane" in name:
        return "sugarcane"
    if "rice" in name:
        return "rice"
    if "cotton" in name:
        return "cotton"
    if "tobacco" in name:
        return "tobacco"
    return "default"


def read_catalogue_text() -> str:
    import zipfile
    import xml.etree.ElementTree as ET

    if not CATALOGUE_DOCX.exists():
        raise SystemExit(f"Missing catalogue: {CATALOGUE_DOCX}")
    with zipfile.ZipFile(CATALOGUE_DOCX) as archive:
        xml = archive.read("word/document.xml")
    root = ET.fromstring(xml)
    paragraphs = []
    for paragraph in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"):
        parts = []
        for node in paragraph.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"):
            if node.text:
                parts.append(node.text)
            if node.tail:
                parts.append(node.tail)
        line = "".join(parts).strip()
        if line:
            paragraphs.append(line)
    return "\n".join(paragraphs)


def parse_catalogue(text: str) -> dict:
    start = text.find("Group 1 — Crop Production\n1. Cool-Season Cereals")
    end = text.find("4. Verified Decision Rule Library")
    if start < 0 or end < 0:
        raise RuntimeError("Catalogue susceptibility section was not found.")
    lines = [line.strip() for line in text[start:end].splitlines()]
    components: dict[str, dict] = {}
    current = None
    profile = "default"
    phase_id = None
    phase_label = None
    pending = None
    destination = None

    def ensure_phase():
        profiles = current["profiles"].setdefault(profile, {})
        return profiles.setdefault(phase_id, {"label": phase_label, "susceptibility": {}})

    for line in lines:
        if not line:
            continue
        cid = _title_id(line)
        if cid:
            current = components.setdefault(cid, {"overall": {}, "profiles": {}})
            profile = "default"
            phase_id = None
            destination = None
            pending = None
            continue
        if current is None:
            continue
        if "Matrix:" in line or line.startswith("Operational Condition/State Susceptibility"):
            profile = _profile_name(line)
            phase_id = None
            destination = None
            pending = None
            continue
        if line.startswith((
            "Growth Phase:", "Production Stage:", "Operational State:",
            "Production Phase:", "Operational Stage:",
        )):
            phase_label = line.split(":", 1)[1].strip()
            phase_id = slug(phase_label)
            destination = "phase"
            pending = None
            ensure_phase()
            continue
        if line in HAZARD_LABELS:
            pending = HAZARD_LABELS[line]
            if destination is None:
                destination = "overall"
            continue
        if pending and re.fullmatch(r"\d{1,3}", line):
            score = int(line)
            if destination == "phase":
                ensure_phase()["susceptibility"][pending] = score
            else:
                current["overall"][pending] = score
            pending = None
    return {"hazards": HAZARDS, "components": components}


def _check_catalogue(catalogue: dict) -> None:
    components = catalogue["components"]
    missing = [key for key in TITLES.values() if key not in components]
    if missing:
        raise RuntimeError(f"Missing components: {missing}")
    for cid, expected in EXPECTED_OVERALL.items():
        overall = components[cid]["overall"]
        got = [overall.get(hazard) for hazard in HAZARDS]
        if got != expected:
            raise RuntimeError(f"{cid} overall susceptibility parsed as {got}, expected {expected}")
        for hazard in HAZARDS:
            if hazard not in overall:
                raise RuntimeError(f"{cid} missing {hazard}")
        for profile, phases in components[cid]["profiles"].items():
            for phase_id, phase in phases.items():
                absent = [hazard for hazard in HAZARDS if hazard not in phase["susceptibility"]]
                if absent:
                    raise RuntimeError(f"{cid}/{profile}/{phase_id} missing {absent}")


def band(score, lo=None, hi=None):
    item = {"score": score}
    if lo is not None:
        item["min"] = lo
    if hi is not None:
        item["max"] = hi
    return item


def bands(*rows):
    return [band(score, lo, hi) for score, lo, hi in rows]


CRIT = "CRITICAL/EMERGENCY"
REST = "MITIGATE/RESTRICT"
CAUT = "CAUTION/PREPARE"
MON = "MONITOR"


def cond_all(*items):
    return {"all": [list(item) for item in items]}


def cond_any(*items):
    return {"any": [list(item) for item in items]}


def rule(rid, when, decision, action, hard=False):
    return {
        "id": rid,
        "when": when,
        "decision": decision,
        "hard_stop": hard,
        "action": action,
    }


def compound(rid, hazards, interaction, mechanism, dedupe=None, score_mode=None):
    item = {
        "id": rid,
        "hazards": hazards,
        "interaction": interaction,
        "min_hazard_severity": 25,
        "mechanism": mechanism,
    }
    if dedupe:
        item["dedupe_groups"] = dedupe
    if score_mode:
        item["score_mode"] = score_mode
    return item


WATER = ["Drought", "SoilMoistureDry"]


def heat_crop(default, phases=None):
    return {"default": default, "phases": phases or {}}


def component(**kwargs):
    kwargs.setdefault("companions", [])
    kwargs.setdefault("context_rules", [])
    kwargs.setdefault("compound_rules", [])
    kwargs.setdefault("hard_limit_rules", [])
    kwargs.setdefault("limits", {})
    kwargs.setdefault("limit_provenance", {})
    kwargs.setdefault("crops", [])
    kwargs.setdefault("wind_limits_by_crop", {})
    return kwargs


def build_rules() -> dict:
    wheat_wind = "WEB_VERIFIED S12 wheat lodging screening, 16.5 m/s (59.4 km/h) at 10 m."
    oats_wind = "WEB_VERIFIED S12 oat lodging screening, 15.1 m/s (54.4 km/h) at 10 m."
    maize_wind = "WEB_VERIFIED S12 maize lodging screening, 11.5 m/s (41.4 km/h). Sorghum and millet need their own value."
    canola_wind = "WEB_VERIFIED S12 oilseed-rape lodging screening, 14.8 m/s (53.3 km/h)."
    gust_note = "MODEL_DEFAULT gust screen is 1.15 times the 10 m lodging wind. A measured gust limit replaces it."
    design_wind = "DESIGN_REQUIRED. Ratio scoring uses the model screen until verified_design_wind_kmh is supplied. The hard stop uses only the verified value."
    return {
        "version": "1.0",
        "groundwater_excluded": True,
        "decision_bands": [
            {"min": 0, "max": 19.999, "decision": "NORMAL"},
            {"min": 20, "max": 39.999, "decision": "MONITOR"},
            {"min": 40, "max": 59.999, "decision": "CAUTION/PREPARE"},
            {"min": 60, "max": 79.999, "decision": "MITIGATE/RESTRICT"},
            {"min": 80, "max": 100, "decision": "CRITICAL/EMERGENCY"},
        ],
        "interaction_lambdas": {"moderate": 0.25, "strong": 0.5, "critical": 0.75},
        "composite_weights": {"controlling": 0.7, "background": 0.3},
        "global_scoring": {
            "ambient_temp_c": {
                "bands": bands((0, None, 29.999), (25, 30, 34.999), (50, 35, 39.999), (75, 40, 44.999), (100, 45, None)),
                "source": "MODEL_DEFAULT local-climatology screen used when a crop cardinal threshold must not be transferred.",
            },
            "storage_temp_c": {
                "bands": bands((0, None, 24.999), (25, 25, 29.999), (50, 30, 34.999), (75, 35, 39.999), (100, 40, None)),
                "source": "MODEL_DEFAULT warm-storage heat screen. Commodity and facility setpoints override it.",
            },
            "thi": {
                "bands": bands((0, None, 67.999), (50, 68, 71.999), (75, 72, 77.999), (100, 78, None)),
                "source": "WEB_VERIFIED S17 dairy THI screen. High-producing cows can be affected from THI 68.",
            },
            "poultry_temp_c": {
                "bands": bands((0, None, 24.999), (50, 25, 29.999), (75, 30, 34.999), (100, 35, None)),
                "source": "WEB_VERIFIED S18 adult/growing poultry screen. Age and strain setpoints override it.",
            },
            "disease_rh_pct": {
                "bands": bands((0, None, 69.999), (25, 70, 79.999), (50, 80, 89.999), (100, 90, None)),
                "source": "MODEL disease/leaf-wetness fallback. At or above 90% RH, duration sets 75 from 6 hours and 100 from 10 hours.",
            },
            "storage_rh_pct": {
                "bands": bands((0, None, 64.999), (25, 65, 69.999), (75, 70, 84.999), (100, 85, None)),
                "source": "WEB_VERIFIED S19/S20. Below 65% RH is preferred; 65-70% is caution; 70% and above is high risk.",
            },
            "poultry_rh_pct": {
                "bands": bands((0, None, 59.999), (25, 60, 69.999), (50, 70, 79.999), (75, 80, 89.999), (100, 90, None)),
                "source": "MODEL poultry humidity screen. RH above 80% adds heat and litter risk.",
            },
            "dew_spread_c": {
                "bands": bands((100, None, 1), (75, 1.000001, 2), (50, 2.000001, 3), (25, 3.000001, 5), (0, 5.000001, None)),
                "source": "Methodology dew-spread screen. Surface temperature at or below dew point is direct condensation.",
            },
            "visibility_m": {
                "bands": bands((100, None, 199.999), (75, 200, 499.999), (50, 500, 999.999), (25, 1000, 4999.999), (0, 5000, None)),
                "source": "WEB_VERIFIED S21. Dust/sandstorm visibility is below 1000 m; below 200 m is the severe screen.",
            },
            "rain_24h_mm": {
                "bands": bands((0, None, 9.999), (25, 10, 19.999), (50, 20, 49.999), (75, 50, 99.999), (100, 100, None)),
                "source": "Climatic fallback. R10 is 10 mm/day and R20 is 20 mm/day. Local R95p/R99p and hydraulic capacity override it.",
            },
            "waterlogging_h": {
                "bands": bands((0, None, 0), (25, 0.000001, 23.999), (50, 24, 47.999), (75, 48, 95.999), (100, 96, None)),
                "source": "Generic non-rice waterlogging screen. Crop evidence overrides it.",
            },
            "soil_saturation_pct": {
                "bands": bands((0, None, 79.999), (25, 80, 89.999), (50, 90, 94.999), (75, 95, 98.999), (100, 99, None)),
                "source": "MODEL_DEFAULT wet-soil screen. Measured trafficability overrides it.",
            },
            "dr_raw": {
                "bands": bands((0, None, 0.75), (25, 0.750001, 1), (50, 1.000001, 1.25), (75, 1.250001, 1.5), (100, 1.500001, None)),
                "source": "WEB_VERIFIED S02. Crop stress begins as root-zone depletion exceeds readily available water.",
            },
            "water_supply_ratio": {
                "bands": bands((100, None, 0.399999), (75, 0.4, 0.599999), (50, 0.6, 0.799999), (25, 0.8, 0.999999), (0, 1, None)),
                "source": "WEB_VERIFIED S01 supply divided by validated demand.",
            },
            "solar_mj_m2_day": {
                "bands": bands((0, None, 17.999), (25, 18, 21.999), (50, 22, 25.999), (75, 26, 29.999), (100, 30, None)),
                "source": "MODEL_DEFAULT daily-solar screen. A local percentile replaces it.",
            },
            "solar_percentile": {
                "bands": bands((0, None, 74.999), (25, 75, 89.999), (50, 90, 94.999), (75, 95, 98.999), (100, 99, None)),
                "source": "Methodology local daily-solar percentile scale.",
            },
            "flood_depth_m": {
                "bands": bands((0, None, 0), (25, 0.000001, 0.049999), (50, 0.05, 0.149999), (75, 0.15, 0.299999), (100, 0.3, None)),
                "source": "MODEL_DEFAULT infrastructure flood-depth screen. Site design flood overrides it.",
            },
            "road_flood_depth_m": {
                "bands": bands((0, None, 0), (25, 0.000001, 0.049999), (50, 0.05, 0.099999), (75, 0.1, 0.149999), (100, 0.15, None)),
                "source": "WEB_VERIFIED S28. 0.15 m of moving water is the no-drive screen.",
            },
            "night_temp_c": {
                "bands": bands((0, None, 18), (25, 18.000001, 20), (50, 20.000001, 22), (75, 22.000001, 24), (100, 24.000001, None)),
                "source": "WEB_VERIFIED S08. Tomato night temperature above 20 C is an adverse reproductive screen.",
            },
            "leaf_wetness_h": {
                "bands": bands((0, None, 1.999), (25, 2, 5.999), (50, 6, 9.999), (75, 10, 13.999), (100, 14, None)),
                "source": "MODEL_DEFAULT leaf-wetness duration screen. A crop disease model overrides it.",
            },
            "setpoint_deviation_c": {
                "bands": bands((0, None, 1), (25, 1.000001, 2), (50, 2.000001, 5), (75, 5.000001, 8), (100, 8.000001, None)),
                "source": "MODEL_DEFAULT setpoint deviation. A product or curing schedule replaces it.",
            },
        },
        "components": {
            "cool_cereals": component(
                name="Cool-Season Cereals & Field Crops",
                group="Crop production",
                reference_crop="wheat",
                crops=["wheat", "barley", "oats"],
                summary="Wheat is the reference crop. Flowering heat, grain-filling heat, lodging wind, and waterlogging duration are verified screens.",
                heat={"mode": "crop_phase", "crops": {"wheat": heat_crop({"t_on": 28, "t_crit": 40}, {"flowering": {"t_on": 21, "t_crit": 31}, "grain_filling": {"t_on": 20.7, "t_crit": 35.4}})}},
                humidity_mode="disease", flood_mode="waterlogging", soil_mode="both",
                wind_limits_by_crop={"wheat": {"wind_kmh": 59.4, "gust_kmh": 68.3}, "oats": {"wind_kmh": 54.4, "gust_kmh": 62.6}},
                limits={"wind_limit_kmh": 60, "gust_limit_kmh": 69, "raw_fraction": 0.5},
                limit_provenance={"wind_limit_kmh": wheat_wind, "gust_limit_kmh": gust_note, "oats_wind_kmh": oats_wind},
                compound_rules=[
                    compound("R01-C01", ["Heatwave", "Drought", "SoilMoistureDry"], "critical", "Reproductive heat with root-zone water deficit sharply increases sterility and grain-filling loss.", [WATER]),
                    compound("R01-C02", ["HeavyRainfall", "Flooding", "SoilMoistureWet"], "critical", "Saturated soil plus ponding raises root hypoxia and lodging risk."),
                    compound("R01-C03", ["ExtremeWind", "WindGust", "HeavyRainfall"], "critical", "Wind plus a wet canopy and wet soil increases lodging."),
                    compound("R01-C04", ["Humidity", "DewPoint"], "strong", "High humidity and condensation or leaf wetness increase disease-conducive conditions."),
                ],
                context_rules=[
                    rule("R01-H01", cond_all(("crop", "==", "wheat"), ("phase", "==", "flowering"), ("tmax_c", ">=", 31)), CRIT, "Critical heat alert: wheat maximum temperature is at or above 31 C during anthesis.", True),
                    rule("R01-H02", cond_all(("crop", "==", "wheat"), ("phase", "==", "grain_filling"), ("tmax_c", ">=", 35.4)), CRIT, "Critical heat alert: wheat maximum temperature is at or above 35.4 C during grain filling.", True),
                    rule("R01-H03", cond_all(("waterlogging_duration_h", ">=", 96)), CRIT, "Critical waterlogging: duration is at or above 96 hours for the wheat screen.", True),
                    rule("R01-H03B", cond_all(("waterlogging_duration_h", ">=", 72)), REST, "Restrict operations and inspect the crop: waterlogging has reached 72 hours. Higher temperature and a reproductive stage increase damage."),
                    rule("R01-H04", cond_all(("harvest_active", "==", True), ("rain_rate_mm_h", ">", 0)), REST, "Restrict harvest and reassess grain moisture before resuming."),
                ],
            ),
            "warm_cereals": component(
                name="Warm-Season Cereals",
                group="Crop production",
                reference_crop="maize",
                crops=["maize", "sorghum", "millet"],
                summary="Maize is the reference crop. Pollination heat, grain-filling heat, lodging wind, and waterlogging duration are verified screens.",
                heat={"mode": "crop_phase", "crops": {"maize": heat_crop({"t_on": 32, "t_crit": 42}, {"tasseling_flowering": {"t_on": 30, "t_crit": 37}, "pollination": {"t_on": 30, "t_crit": 37}, "grain_filling": {"t_on": 30, "t_crit": 36}})}},
                humidity_mode="disease", flood_mode="waterlogging", soil_mode="both",
                wind_limits_by_crop={"maize": {"wind_kmh": 41.4, "gust_kmh": 47.6}},
                limits={"wind_limit_kmh": 60, "gust_limit_kmh": 69, "raw_fraction": 0.5},
                limit_provenance={"wind_limit_kmh": maize_wind, "gust_limit_kmh": gust_note},
                compound_rules=[
                    compound("R02-C01", ["Heatwave", "Drought", "SoilMoistureDry"], "critical", "Combined reproductive heat and water deficit threatens pollen viability and kernel set.", [WATER]),
                    compound("R02-C02", ["ExtremeWind", "WindGust", "HeavyRainfall"], "critical", "High wind and wet soil or canopy increase stalk and root lodging."),
                    compound("R02-C03", ["Flooding", "SoilMoistureWet"], "critical", "Waterlogging plus saturation causes root hypoxia."),
                    compound("R02-C04", ["Humidity", "DewPoint"], "strong", "Persistent moisture increases foliar and ear disease pressure."),
                ],
                context_rules=[
                    rule("R02-H01", cond_all(("crop", "==", "maize"), ("phase", "in", ["tasseling_flowering", "pollination", "flowering"]), ("tmax_c", ">=", 37)), CRIT, "Critical maize heat alert: maximum temperature is at or above 37 C during tasseling, flowering, or pollination.", True),
                    rule("R02-H02", cond_all(("crop", "==", "maize"), ("phase", "in", ["tasseling_flowering", "pollination", "flowering"]), ("tmax_c", ">=", 35)), REST, "Restrict and protect maize water status: reproductive temperature is at or above 35 C."),
                    rule("R02-H03", cond_all(("waterlogging_duration_h", ">=", 144)), CRIT, "Critical maize waterlogging screen: duration is at or above 6 days.", True),
                    rule("R02-H03B", cond_all(("waterlogging_duration_h", ">=", 72)), REST, "Restrict: maize waterlogging has reached 72 hours. Early vegetative stages are especially sensitive."),
                    rule("R02-H03C", cond_all(("waterlogging_duration_h", ">=", 48)), CAUT, "Prepare: maize waterlogging has reached 48 hours."),
                ],
            ),
            "high_water": component(
                name="High-Water-Requirement Crops",
                group="Crop production",
                reference_crop="rice",
                crops=["rice", "sugarcane"],
                summary="Rice and sugarcane use separate phase profiles. Normal paddy ponding is not scored as flooding.",
                heat={"mode": "crop_phase", "crops": {"rice": heat_crop({"t_on": 32, "t_crit": 42}, {"flowering": {"t_on": 30, "t_crit": 35}})}},
                humidity_mode="disease", flood_mode="high_water", soil_mode="both", companions=["WaterSupply"],
                wind_limits_by_crop={},
                limits={"wind_limit_kmh": 60, "gust_limit_kmh": 69, "raw_fraction": 0.5},
                limit_provenance={"wind_limit_kmh": "MODEL_DEFAULT tall-canopy wind screen. Rice and sugarcane lodging limits are cultivar specific.", "flooding": "WEB_VERIFIED S07/S16. Normal paddy ponding is excluded. Sugarcane damage after 14 days is genotype and site dependent."},
                compound_rules=[
                    compound("R03-C01", ["Heatwave", "Humidity"], "strong", "High humidity can worsen rice flowering heat sterility."),
                    compound("R03-C02", ["Drought", "SoilMoistureDry", "WaterSupply"], "critical", "Demand exceeds available irrigation and root-zone reserves.", [WATER]),
                    compound("R03-C03", ["HeavyRainfall", "Flooding", "SoilMoistureWet"], "strong", "Rice paddy ponding may be normal. Uncontrolled submergence and sugarcane waterlogging are damaging."),
                    compound("R03-C04", ["WindGust", "HeavyRainfall"], "strong", "Lodging risk increases in tall rice and sugarcane canopies."),
                ],
                context_rules=[
                    rule("R03-H01", cond_all(("crop", "==", "rice"), ("phase", "==", "flowering"), ("tmax_c", ">=", 35)), CRIT, "Critical rice heat alert: flowering maximum temperature is at or above 35 C.", True),
                    rule("R03-H02", cond_all(("crop", "==", "rice"), ("phase", "==", "flowering"), ("tmax_c", ">=", 33.7), ("hours_above_33_7", ">=", 1)), REST, "Restrict and mitigate: about 33.7 C for one hour at rice flowering can induce sterility. A daily maximum is treated as that hour unless hours above 33.7 C are entered."),
                    rule("R03-H03", cond_all(("crop", "==", "sugarcane"), ("waterlogging_duration_d", ">", 14), ("sugarcane_waterlogging_tolerance_override", "!=", True)), CRIT, "Critical sugarcane waterlogging screen: shallow standing water or saturation exceeds 14 days and no local tolerance override is set.", True),
                    rule("R03-H04", cond_all(("critical_water_phase", "==", True), ("water_supply_ratio", "<", 0.4)), CRIT, "Critical water-deficit alert during a priority phase. Prioritise rice panicle initiation and flowering, or sugarcane grand growth.", True),
                ],
            ),
            "vegetables": component(
                name="Vegetables & Short-Cycle Horticultural Crops",
                group="Crop production",
                reference_crop="tomato",
                crops=["tomato", "potato", "onion", "chili", "leafy_vegetables"],
                summary="Tomato and potato are the reference crops. Other vegetables keep the phase susceptibility but do not inherit those temperature thresholds.",
                heat={"mode": "crop_phase", "crops": {
                    "tomato": heat_crop({"t_on": 30, "t_crit": 38}, {"flowering": {"t_on": 30, "t_crit": 35}, "tuber_bulb_fruit_development": {"t_on": 30, "t_crit": 35}}),
                    "potato": heat_crop({"t_on": 24, "t_crit": 34}, {"tuber_bulb_fruit_development": {"t_on": 22, "t_crit": 30}}),
                }},
                humidity_mode="disease", flood_mode="waterlogging", soil_mode="both",
                companions=["NightTemperature", "LeafWetness"],
                limits={"wind_limit_kmh": 50, "gust_limit_kmh": 58, "raw_fraction": 0.4},
                limit_provenance={"wind_limit_kmh": "MODEL_DEFAULT vegetable canopy screen. Crop support and cultivar override it.", "heat": "WEB_VERIFIED S08 tomato and S09 potato."},
                compound_rules=[
                    compound("R04-C01", ["Heatwave", "NightTemperature", "SoilMoistureDry"], "critical", "Reproductive or tuber heat plus water stress reduces fruit and tuber set."),
                    compound("R04-C02", ["HeavyRainfall", "Flooding", "SoilMoistureWet"], "critical", "Rapid root-zone hypoxia and disease pressure."),
                    compound("R04-C03", ["Humidity", "DewPoint", "LeafWetness"], "critical", "Moist canopy conditions increase disease risk. A crop disease model should override this screen."),
                    compound("R04-C04", ["Heatwave", "SolarRadiation"], "strong", "Sunscald and canopy temperature risk."),
                ],
                context_rules=[
                    rule("R04-H01", cond_all(("crop", "==", "tomato"), ("phase", "in", ["flowering", "fruit_set", "tuber_bulb_fruit_development"]), ("tmax_c", ">=", 35)), CRIT, "Critical tomato heat alert during flowering or fruit set.", True),
                    rule("R04-H02", cond_all(("crop", "==", "tomato"), ("phase", "in", ["flowering", "fruit_set", "tuber_bulb_fruit_development"]), ("tmax_c", ">=", 32)), REST, "Restrict: tomato flowering or fruit set is at or above 32 C."),
                    rule("R04-H02B", cond_all(("crop", "==", "tomato"), ("phase", "in", ["flowering", "fruit_set", "tuber_bulb_fruit_development"]), ("tmax_c", ">=", 30)), CAUT, "Prepare: tomato fruit set declines above about 30 C."),
                    rule("R04-H03", cond_all(("crop", "==", "potato"), ("phase", "in", ["tuber_initiation", "tuber_bulking", "tuber_bulb_fruit_development"]), ("tmax_c", ">=", 30)), CRIT, "Critical potato tuber heat screen: maximum temperature is at or above 30 C.", True),
                    rule("R04-H03B", cond_all(("crop", "==", "potato"), ("phase", "in", ["tuber_initiation", "tuber_bulking", "tuber_bulb_fruit_development"]), ("tmax_c", ">=", 25)), REST, "Restrict: potato tuber initiation or bulking is at or above 25 C."),
                    rule("R04-H04", cond_all(("crop", "in", ["tomato", "potato"]), ("waterlogging_duration_h", ">=", 72)), CRIT, "Critical tomato or potato waterlogging screen at 72 hours unless local tolerance data override it.", True),
                    rule("R04-H04B", cond_all(("crop", "in", ["tomato", "potato"]), ("waterlogging_duration_h", ">=", 48)), REST, "Restrict: tomato or potato waterlogging has reached 48 hours."),
                    rule("R04-H04C", cond_all(("crop", "in", ["tomato", "potato"]), ("waterlogging_duration_h", ">=", 24)), CAUT, "Prepare: tomato or potato waterlogging has reached 24 hours."),
                ],
            ),
            "pulses": component(
                name="Pulses, Legumes & Oilseeds",
                group="Crop production",
                reference_crop="chickpea",
                crops=["chickpea", "lentil", "soybean", "canola", "mung_bean", "pea", "mustard", "sunflower"],
                summary="Chickpea, lentil, soybean, and canola supply the verified screens. Other species keep phase susceptibility only.",
                heat={"mode": "crop_phase", "crops": {
                    "chickpea": heat_crop({"t_on": 30, "t_crit": 40}, {"flowering": {"t_on": 30, "t_crit": 35}, "pod_seed_development": {"t_on": 30, "t_crit": 35}}),
                    "lentil": heat_crop({"t_on": 32, "t_crit": 42}, {"flowering": {"t_on": 32, "t_crit": 40}, "pod_seed_development": {"t_on": 32, "t_crit": 40}, "seed_filling": {"t_on": 32, "t_crit": 40}}),
                }},
                humidity_mode="disease", flood_mode="waterlogging", soil_mode="both",
                wind_limits_by_crop={"canola": {"wind_kmh": 53.3, "gust_kmh": 61.3}},
                limits={"wind_limit_kmh": 60, "gust_limit_kmh": 69, "raw_fraction": 0.5},
                limit_provenance={"wind_limit_kmh": canola_wind, "heat": "WEB_VERIFIED S10 chickpea and lentil. Soybean flooding is S14."},
                compound_rules=[
                    compound("R05-C01", ["Heatwave", "Drought", "SoilMoistureDry"], "critical", "Reproductive heat and water deficit reduce pod and seed set.", [WATER]),
                    compound("R05-C02", ["Flooding", "SoilMoistureWet"], "critical", "Saturation suppresses root function and nodulation."),
                    compound("R05-C03", ["Humidity", "DewPoint"], "strong", "High canopy moisture increases disease risk."),
                    compound("R05-C04", ["WindGust", "HeavyRainfall"], "strong", "Lodging and pod-shatter risk increase in susceptible crops."),
                ],
                context_rules=[
                    rule("R05-H01", cond_all(("crop", "==", "chickpea"), ("phase", "in", ["flowering", "pod_development", "pod_seed_development"]), ("tmax_c", ">=", 35)), CRIT, "Critical chickpea heat alert during flowering or pod development.", True),
                    rule("R05-H02", cond_all(("crop", "==", "soybean"), ("waterlogging_duration_h", ">=", 144)), CRIT, "Critical soybean waterlogging screen at 6 days.", True),
                    rule("R05-H02B", cond_all(("crop", "==", "soybean"), ("waterlogging_duration_h", ">=", 96)), REST, "Restrict: soybean waterlogging has reached 4 days."),
                    rule("R05-H02C", cond_all(("crop", "==", "soybean"), ("waterlogging_duration_h", ">=", 48)), CAUT, "Prepare: soybean often tolerates about 48 hours of waterlogging."),
                    rule("R05-H03", cond_all(("crop", "==", "lentil"), ("phase", "in", ["reproductive", "flowering", "pod_seed_development", "seed_filling"]), ("tmax_c", ">=", 40)), CRIT, "Critical lentil reproductive heat screen at 40 C.", True),
                    rule("R05-H03B", cond_all(("crop", "==", "lentil"), ("phase", "in", ["reproductive", "flowering", "pod_seed_development", "seed_filling"]), ("tmax_c", ">=", 38)), REST, "Restrict: lentil reproductive temperature is at or above 38 C."),
                    rule("R05-H03C", cond_all(("crop", "==", "lentil"), ("phase", "in", ["reproductive", "flowering", "pod_seed_development", "seed_filling"]), ("tmax_c", ">=", 35)), CAUT, "Prepare: lentil reproductive temperature is at or above 35 C."),
                ],
            ),
            "fiber": component(
                name="Fiber & Industrial Crops",
                group="Crop production",
                reference_crop="cotton",
                crops=["cotton", "tobacco"],
                summary="Cotton heat and waterlogging are phase specific. Tobacco curing follows the barn setpoint rather than a universal temperature.",
                heat={"mode": "crop_phase", "crops": {"cotton": heat_crop({"t_on": 32, "t_crit": 42}, {"flowering": {"t_on": 29, "t_crit": 40}, "boll_development": {"t_on": 29, "t_crit": 40}})}},
                humidity_mode="disease", flood_mode="waterlogging", soil_mode="both",
                limits={"wind_limit_kmh": 55, "gust_limit_kmh": 63, "raw_fraction": 0.5},
                limit_provenance={"wind_limit_kmh": "MODEL_DEFAULT fiber-crop wind screen.", "heat": "WEB_VERIFIED S11 cotton and S15 cotton waterlogging. Tobacco curing is DESIGN."},
                compound_rules=[
                    compound("R06-C01", ["Heatwave", "SoilMoistureDry"], "critical", "Heat and water deficit raise square and boll shedding."),
                    compound("R06-C02", ["Heatwave", "Flooding"], "critical", "Compound heat and waterlogging can exceed either stress alone."),
                    compound("R06-C03", ["HeavyRainfall", "Flooding"], "critical", "Field saturation and boll or leaf disease risk."),
                    compound("R06-C04", ["Humidity", "DewPoint"], "strong", "Persistent humidity affects disease and tobacco curing."),
                ],
                context_rules=[
                    rule("R06-H01", cond_all(("crop", "==", "cotton"), ("phase", "==", "flowering"), ("waterlogging_duration_h", ">=", 48)), CRIT, "Critical: flowering cotton can be materially damaged by about 2 days of waterlogging.", True),
                    rule("R06-H02", cond_all(("crop", "==", "cotton"), ("phase", "==", "squaring"), ("waterlogging_duration_h", ">=", 96)), CRIT, "Critical: cotton squaring waterlogging has reached about 4 days.", True),
                    rule("R06-H03", cond_all(("crop", "==", "cotton"), ("phase", "in", ["flowering", "boll_development"]), ("tmax_c", ">=", 40)), CRIT, "Critical cotton heat alert during flowering or boll development.", True),
                    rule("R06-H03B", cond_all(("crop", "==", "cotton"), ("phase", "in", ["flowering", "boll_development"]), ("tmax_c", ">=", 35)), REST, "Restrict: cotton boll retention is strongly affected above about 35 C."),
                    rule("R06-H03C", cond_all(("crop", "==", "cotton"), ("phase", "in", ["flowering", "boll_development"]), ("tmax_c", ">=", 32)), CAUT, "Prepare: cotton fruiting efficiency declines above about 29-32 C."),
                    rule("R06-H04", cond_all(("crop", "==", "tobacco"), ("phase", "==", "curing"), ("setpoint_deviation_c", ">", 5)), CRIT, "Critical model screen: tobacco curing temperature deviates from the barn setpoint by more than 5 C.", True),
                    rule("R06-H04B", cond_all(("crop", "==", "tobacco"), ("phase", "==", "curing"), ("setpoint_deviation_c", ">", 2)), CAUT, "Prepare: tobacco curing temperature deviates from the barn setpoint by more than 2 C."),
                ],
            ),
            "fruit": component(
                name="Fruit & Orchard Crops",
                group="Crop production",
                reference_crop=None,
                crops=["mango", "citrus", "apple", "peach", "date"],
                summary="Orchard heat, wind, and rootstock flood tolerance are cultivar specific. Chill suitability and access hazards are direct rules.",
                heat={"mode": "ambient"},
                humidity_mode="disease", flood_mode="waterlogging", soil_mode="both",
                companions=["LeafWetness"],
                limits={"wind_limit_kmh": 60, "gust_limit_kmh": 69, "raw_fraction": 0.5},
                limit_provenance={"wind_limit_kmh": "CONFIG orchard, trellis, and fruit-load wind limit is required. 60 km/h is only a model screen.", "heat": "CONFIG species and cultivar heat threshold, or the local 95th/99th maximum-temperature percentile.", "chill": "WEB_VERIFIED S25 Safe Winter Chill."},
                compound_rules=[
                    compound("R07-C01", ["Heatwave", "Drought", "SoilMoistureDry"], "critical", "Fruit set, fruit sizing, and sunburn risk increase under combined stress.", [WATER]),
                    compound("R07-C02", ["WindGust", "HeavyRainfall"], "critical", "Fruit drop, branch damage, and trellis damage."),
                    compound("R07-C03", ["Humidity", "DewPoint", "LeafWetness"], "critical", "Fungal disease risk during bloom and fruit development."),
                    compound("R07-C04", ["Heatwave", "SolarRadiation"], "critical", "Sunburn and fruit-surface heating."),
                ],
                context_rules=[
                    rule("R07-H01", cond_all(("chill_requirement_exceeds_safe_winter_chill", "==", True)), CRIT, "Critical long-term suitability flag: the cultivar chill requirement exceeds local Safe Winter Chill.", True),
                    rule("R07-H02", cond_any(("orchard_flood_reaches_graft_union", "==", True), ("unsafe_orchard_access", "==", True)), CRIT, "Critical operational flag: floodwater reaches the graft union or trunk, or orchard access is unsafe.", True),
                    rule("R07-H03", cond_all(("waterlogging_duration_h", ">=", 168)), CRIT, "Critical generic orchard flood screen at 7 days. Species and rootstock evidence override it.", True),
                    rule("R07-H03B", cond_all(("waterlogging_duration_h", ">=", 72)), REST, "Restrict: generic orchard root-zone saturation has reached 72 hours."),
                    rule("R07-H03C", cond_all(("waterlogging_duration_h", ">=", 24)), CAUT, "Prepare: generic orchard root-zone saturation has reached 24 hours."),
                ],
            ),
            "irrigation": component(
                name="Irrigation Systems",
                group="Farm water and irrigation",
                summary="Sprinkler wind, supply ratio, root-zone depletion, and flooded electrical plant are the controlling screens.",
                heat={"mode": "ambient"}, humidity_mode="disease", flood_mode="infrastructure", soil_mode="both",
                companions=["WaterSupply"],
                limits={"wind_limit_kmh": 60, "gust_limit_kmh": 69, "raw_fraction": 0.5},
                limit_provenance={"sprinkler_wind": "WEB_VERIFIED S22. Wind above 3.5 m/s is not a standard sprinkler condition. Drip and subsurface systems are outside this rule.", "supply": "WEB_VERIFIED S01/S02."},
                compound_rules=[
                    compound("R08-C01", ["Drought", "SoilMoistureDry", "Heatwave"], "critical", "High atmospheric demand plus root-zone deficit sharply increases irrigation requirement.", [WATER]),
                    compound("R08-C02", ["ExtremeWind", "Drought"], "strong", "Wind increases evaporative loss and degrades sprinkler uniformity."),
                    compound("R08-C03", ["HeavyRainfall", "SoilMoistureWet"], "strong", "Wet soil plus forecast rain creates over-irrigation and waterlogging risk."),
                    compound("R08-C04", ["Flooding", "SoilMoistureWet"], "critical", "Saturation plus inundation requires irrigation shutdown."),
                ],
                context_rules=[
                    rule("R08-H01", cond_all(("irrigation_method", "==", "sprinkler"), ("wind_speed_m_s", ">", 3.5)), REST, "Restrict sprinkler operation above 3.5 m/s. Shift timing or method. Drip and subsurface systems are outside this rule."),
                    rule("R08-H01B", cond_all(("irrigation_method", "==", "sprinkler"), ("wind_speed_m_s", ">=", 5)), CRIT, "Stop sprinkler application at or above 5.0 m/s.", True),
                    rule("R08-H02", cond_all(("water_supply_ratio", "<", 0.4)), CRIT, "Critical water-supply alert: available supply is below 40% of validated demand.", True),
                    rule("R08-H02B", cond_all(("water_supply_ratio", "<", 0.6)), REST, "Restrict demand: supply is below 60% of validated demand. Prioritise critical growth stages."),
                    rule("R08-H02C", cond_all(("water_supply_ratio", "<", 0.8)), CAUT, "Prepare: supply is below 80% of validated demand."),
                    rule("R08-H03", cond_all(("electrical_pump_exposed_to_floodwater", "==", True)), CRIT, "Critical: isolate flooded pump electrics before use.", True),
                    rule("R08-H04", cond_all(("dr_raw", ">", 1)), CAUT, "Root-zone depletion exceeds readily available water. Schedule irrigation where supply allows."),
                ],
            ),
            "water_sources": component(
                name="Agricultural Water Sources",
                group="Farm water and irrigation",
                summary="Supply ratio, drought class, and source safety control this component.",
                heat={"mode": "ambient"}, humidity_mode="disease", flood_mode="infrastructure", soil_mode="both",
                companions=["WaterSupply"],
                limits={"wind_limit_kmh": 80, "gust_limit_kmh": 92},
                limit_provenance={"supply": "WEB_VERIFIED S01.", "drought": "WEB_VERIFIED S04."},
                compound_rules=[
                    compound("R09-C02", ["Heatwave", "Drought"], "strong", "Demand rises while supply declines."),
                    compound("R09-C03", ["HeavyRainfall", "Flooding"], "strong", "Surface-water sources may face turbidity, contamination, and access disruption."),
                    compound("R09-C04", ["Drought", "WaterSupply"], "critical", "Meteorological drought combined with a shortfall against validated demand constrains reliable supply."),
                ],
                context_rules=[
                    rule("R09-H01", cond_all(("water_supply_ratio", "<", 0.4)), CRIT, "Critical: verified available supply is below 40% of validated demand.", True),
                    rule("R09-H01B", cond_all(("water_supply_ratio", "<", 0.6)), REST, "Restrict allocation: supply is below 60% of validated demand."),
                    rule("R09-H01C", cond_all(("water_supply_ratio", "<", 0.8)), CAUT, "Prepare: supply is below 80% of validated demand."),
                    rule("R09-H01D", cond_all(("water_supply_ratio", "<", 1)), MON, "Monitor: supply is below validated demand."),
                    rule("R09-H02", cond_all(("source_contaminated_or_unsafe", "==", True)), CRIT, "Stop use of the affected source until it is cleared.", True),
                ],
            ),
            "drainage": component(
                name="Farm Drainage Systems",
                group="Farm water and irrigation",
                summary="Hydraulic capacity controls drainage. No universal millimetres-per-hour capacity is assigned.",
                heat={"mode": "ambient"}, humidity_mode="disease", flood_mode="infrastructure", soil_mode="wet",
                limits={"wind_limit_kmh": 80, "gust_limit_kmh": 92},
                limit_provenance={"drainage_capacity_mm_day": "DESIGN_REQUIRED site hydraulic capacity. Rainfall divided by that capacity is the loading ratio.", "rain": "WEB_VERIFIED S03 R10 and R20 are climatic markers, not a drainage capacity."},
                compound_rules=[
                    compound("R10-C01", ["HeavyRainfall", "SoilMoistureWet"], "critical", "Wet soil reduces storage and infiltration and increases runoff."),
                    compound("R10-C02", ["HeavyRainfall", "Flooding"], "critical", "Hydraulic loading plus inundation indicates drainage exceedance."),
                    compound("R10-C04", ["HeavyRainfall", "SoilMoistureWet", "Flooding"], "critical", "Rain, saturation, and inundation create a critical drainage state."),
                ],
                context_rules=[
                    rule("R10-H01", cond_all(("inflow_capacity_ratio", ">=", 1)), CRIT, "Critical: forecast runoff or inflow has reached verified drainage capacity.", True),
                    rule("R10-H02", cond_all(("drainage_blocked", "==", True), ("heavy_rain_forecast", "==", True)), CRIT, "Critical: clear the blocked drain before the rainfall event where it is safe to do so.", True),
                    rule("R10-H03", cond_all(("soil_saturation_pct", ">=", 99)), CRIT, "Critical wetness screen: relative saturation is at or above 99%.", True),
                ],
            ),
            "soil": component(
                name="Agricultural Soil and Land",
                group="Soil and land",
                summary="Dry depletion, wet trafficability, and wind erosion are scored together.",
                heat={"mode": "ambient"}, humidity_mode="disease", flood_mode="infrastructure", soil_mode="both",
                limits={"wind_limit_kmh": 50, "gust_limit_kmh": 58, "raw_fraction": 0.5},
                limit_provenance={"wind_limit_kmh": "MODEL_DEFAULT bare-soil erosion screen.", "soil": "WEB_VERIFIED S02 and S21, plus the model wetness screen."},
                compound_rules=[
                    compound("R11-C01", ["Drought", "SoilMoistureDry"], "critical", "Meteorological drought plus root-zone depletion increases desiccation and crop stress.", [WATER]),
                    compound("R11-C02", ["ExtremeWind", "DustStorm", "Drought"], "critical", "Dry bare soil plus wind creates erosion and dust risk."),
                    compound("R11-C03", ["HeavyRainfall", "SoilMoistureWet", "Flooding"], "critical", "Saturation plus rainfall raises erosion, compaction, and waterlogging."),
                ],
                context_rules=[
                    rule("R11-H01", cond_any(("visible_soil_pumping", "==", True), ("field_traffic_causes_deep_rutting", "==", True)), CRIT, "Stop heavy traffic: the soil is pumping or field traffic is cutting deep ruts.", True),
                    rule("R11-H02", cond_all(("active_erosion_or_gully_failure", "==", True)), CRIT, "Suspend exposed operations and implement erosion controls.", True),
                    rule("R11-H03", cond_all(("soil_saturation_pct", ">=", 95)), REST, "Restrict traffic: relative saturation is at or above 95%. At or above 99%, or visible pumping, treat the field as critical."),
                ],
            ),
            "livestock": component(
                name="Livestock Production",
                group="Livestock and animal production",
                summary="Dairy heat uses THI and overrides the simple heat-plus-humidity pair. Drinking water and flood access are hard stops.",
                heat={"mode": "thi"}, humidity_mode="disease", flood_mode="infrastructure", soil_mode="both",
                companions=["WaterSupply"],
                limits={"wind_limit_kmh": 70, "gust_limit_kmh": 80},
                limit_provenance={"thi": "WEB_VERIFIED S17.", "water": "WEB_VERIFIED S01. Animal drinking water has priority."},
                compound_rules=[
                    compound("R12-C01", ["Heatwave", "Humidity"], "critical", "THI captures combined heat and humidity and replaces the simple pair score when THI is available.", score_mode="thi_override"),
                    compound("R12-C02", ["Heatwave", "SolarRadiation"], "strong", "Direct radiation increases heat load, especially without shade."),
                    compound("R12-C03", ["Drought", "WaterSupply"], "critical", "Drought reduces drinking and forage water while demand rises."),
                    compound("R12-C04", ["Flooding", "HeavyRainfall"], "critical", "Inundation threatens animals, housing, feed, and access."),
                    compound("R12-C05", ["DustStorm", "ExtremeWind"], "strong", "Respiratory stress and loss of visibility or control."),
                ],
                context_rules=[
                    rule("R12-H01", cond_all(("thi", ">=", 78), ("cooling_or_water_maintained", "!=", True)), CRIT, "Critical dairy heat stress: THI is at or above 78 and cooling or drinking water cannot be confirmed.", True),
                    rule("R12-H02", cond_all(("livestock_housing_or_escape_route_flooded", "==", True)), CRIT, "Move animals to safe ground. Housing or an escape route is inundated.", True),
                    rule("R12-H03", cond_all(("drinking_water_unavailable", "==", True)), CRIT, "Critical: livestock drinking water is unavailable.", True),
                    rule("R12-H04", cond_all(("water_supply_ratio", "<", 0.4)), CRIT, "Critical livestock water supply.", True),
                    rule("R12-H04B", cond_all(("water_supply_ratio", "<", 0.6)), REST, "Restrict non-essential water use and protect animal drinking supply."),
                    rule("R12-H04C", cond_all(("water_supply_ratio", "<", 0.8)), CAUT, "Prepare: livestock water supply is below 80% of demand."),
                ],
            ),
            "poultry": component(
                name="Poultry Production",
                group="Livestock and animal production",
                summary="Adult house-temperature bands are a fallback. Brooding and young-bird setpoints, ventilation, and drinking water override them.",
                heat={"mode": "poultry"}, humidity_mode="poultry", flood_mode="infrastructure", soil_mode="wet",
                companions=["PowerFailure"],
                limits={"wind_limit_kmh": 70, "gust_limit_kmh": 80},
                limit_provenance={"house_temp_c": "WEB_VERIFIED S18 adult/growing screen. Age and strain setpoints override it."},
                compound_rules=[
                    compound("R13-C01", ["Heatwave", "Humidity"], "critical", "High humidity reduces evaporative cooling."),
                    compound("R13-C02", ["Heatwave", "PowerFailure"], "critical", "Cooling or ventilation failure during heat can rapidly become fatal."),
                    compound("R13-C03", ["DustStorm", "Humidity"], "strong", "Particulates plus damp litter and air raise respiratory burden."),
                    compound("R13-C04", ["Flooding", "HeavyRainfall"], "critical", "Housing access, litter, and electrical systems may fail."),
                ],
                context_rules=[
                    rule("R13-H01", cond_all(("house_temp_c", ">=", 35), ("age_strain_plan_acceptable", "!=", True)), CRIT, "Critical poultry heat screen at or above 35 C unless a validated age and strain plan says the condition is acceptable.", True),
                    rule("R13-H02", cond_all(("heat_condition_active", "==", True), ("ventilation_or_power_failed", "==", True)), CRIT, "Critical: ventilation or power has failed during heat. Emergency power is a hard dependency.", True),
                    rule("R13-H03", cond_all(("drinking_water_unavailable", "==", True)), CRIT, "Critical: poultry drinking water is unavailable.", True),
                ],
            ),
            "animal_housing": component(
                name="Animal Housing & Feed Systems",
                group="Livestock and animal production",
                summary="Housing heat follows the animal THI screen. Feed moisture and flood contamination are separate hard rules.",
                heat={"mode": "thi"}, humidity_mode="storage", flood_mode="infrastructure", soil_mode="both",
                limits={"wind_limit_kmh": 90, "gust_limit_kmh": 104},
                limit_provenance={"wind_limit_kmh": design_wind, "feed_rh": "WEB_VERIFIED S19/S20. Commodity moisture is preferred."},
                compound_rules=[
                    compound("R14-C01", ["Heatwave", "Humidity"], "critical", "Indoor heat stress and ventilation load.", score_mode="thi_override"),
                    compound("R14-C02", ["Humidity", "DewPoint"], "strong", "Condensation raises mould, corrosion, and litter risk."),
                    compound("R14-C03", ["HeavyRainfall", "Flooding"], "critical", "Water ingress threatens feed, animals, and utilities."),
                    compound("R14-C04", ["DustStorm", "ExtremeWind"], "strong", "Air quality and building-envelope stress."),
                ],
                context_rules=[
                    rule("R14-H01", cond_all(("ventilation_or_power_failed", "==", True), ("heat_condition_active", "==", True)), CRIT, "Critical: required ventilation has failed while heat is active.", True),
                    rule("R14-H02", cond_all(("feed_floodwater_contact", "==", True)), CRIT, "Critical for the affected feed lot. Isolate or discard it under the applicable feed-safety guidance.", True),
                    rule("R14-H03", cond_all(("animal_escape_route_blocked_by_flood", "==", True)), CRIT, "Critical: the animal escape route is blocked by floodwater.", True),
                    rule("R14-H04", cond_all(("rh_pct", ">=", 70)), REST, "Restrict feed exposure: storage relative humidity is at or above 70%."),
                    rule("R14-H04B", cond_all(("rh_pct", ">=", 65)), CAUT, "Increase mould and moisture control: feed storage relative humidity is at or above 65%."),
                ],
            ),
            "farm_buildings": component(
                name="Farm Buildings & Structures",
                group="Farm infrastructure and equipment",
                summary="Wind and flood hard stops require the verified design value or an observed failure. The numeric wind screen is not a code limit.",
                heat={"mode": "ambient"}, humidity_mode="disease", flood_mode="infrastructure", soil_mode="wet",
                limits={"wind_limit_kmh": 100, "gust_limit_kmh": 115},
                limit_provenance={"wind_limit_kmh": design_wind},
                compound_rules=[
                    compound("R15-C01", ["ExtremeWind", "WindGust"], "critical", "Combined pressure and dynamic loading."),
                    compound("R15-C02", ["HeavyRainfall", "ExtremeWind"], "strong", "Wind-driven rain and envelope leakage."),
                    compound("R15-C03", ["HeavyRainfall", "Flooding"], "critical", "Water ingress and foundation or access risk."),
                    compound("R15-C04", ["Heatwave", "SolarRadiation"], "strong", "Indoor thermal load increases."),
                ],
                context_rules=[
                    rule("R15-H01", cond_all(("design_wind_exceeded", "==", True)), CRIT, "Critical: forecast wind load has reached the verified design wind capacity.", True),
                    rule("R15-H02", cond_all(("structural_damage_observed", "==", True)), CRIT, "Critical pending inspection: structural damage was observed after wind or flood.", True),
                    rule("R15-H03", cond_all(("floodwater_contacts_energized_building_systems", "==", True)), CRIT, "Critical: floodwater contacts energized building systems.", True),
                ],
            ),
            "machinery": component(
                name="Farm Machinery & Equipment",
                group="Farm infrastructure and equipment",
                summary="Trafficability, visibility, and the manufacturer temperature limit control machinery. Soil bearing measurements override the saturation screen.",
                heat={"mode": "ambient"}, humidity_mode="disease", flood_mode="infrastructure", soil_mode="wet",
                limits={"wind_limit_kmh": 70, "gust_limit_kmh": 80, "machine_safe_visibility_m": 200},
                limit_provenance={"machine_safe_visibility_m": "MODEL_DEFAULT severe-dust screen at 200 m. The machine manual overrides it.", "heat": "MANUFACTURER operating temperature governs. No universal machinery heat limit is applied.", "soil": "MODEL saturation screen. Cone index or bearing capacity overrides it."},
                compound_rules=[
                    compound("R16-C01", ["HeavyRainfall", "SoilMoistureWet"], "critical", "Wet soils reduce traction and increase compaction."),
                    compound("R16-C02", ["ExtremeWind", "DustStorm"], "critical", "Visibility and control degradation."),
                    compound("R16-C03", ["Heatwave", "DustStorm"], "strong", "Cooling-system loading and air-filter blockage."),
                    compound("R16-C04", ["Flooding", "SoilMoistureWet"], "critical", "Inundated or weak ground creates bogging and rollover risk."),
                ],
                hard_limit_rules=[
                    {"variable": "visibility_m", "op": "<", "limit_key": "machine_safe_visibility_m", "decision": CRIT, "reason": "Visibility is below the machine safe-visibility screen."},
                ],
                context_rules=[
                    rule("R16-H01", cond_any(("visible_soil_pumping", "==", True), ("machinery_support_unstable", "==", True)), CRIT, "Stop field traffic: the soil is pumping or machinery support is unstable.", True),
                    rule("R16-H03", cond_all(("manufacturer_temperature_limit_exceeded", "==", True)), CRIT, "Critical: the manufacturer operating-temperature limit is exceeded.", True),
                    rule("R16-H04", cond_all(("soil_saturation_pct", ">=", 99)), CRIT, "Critical trafficability screen at or above 99% relative saturation.", True),
                    rule("R16-H04B", cond_all(("soil_saturation_pct", ">=", 95)), REST, "Restrict field traffic: relative saturation is at or above 95%."),
                ],
            ),
            "farm_roads": component(
                name="Farm Roads & Access Infrastructure",
                group="Farm infrastructure and equipment",
                summary="Moving floodwater of 0.15 m closes access. Unsealed-road saturation and visibility add further stops.",
                heat={"mode": "ambient"}, humidity_mode="disease", flood_mode="road", soil_mode="wet",
                limits={"wind_limit_kmh": 80, "gust_limit_kmh": 92, "required_safe_driving_visibility_m": 200},
                limit_provenance={"moving_floodwater_depth_m": "WEB_VERIFIED S28. Never drive through flooded roads.", "required_safe_driving_visibility_m": "MODEL_DEFAULT severe-dust driving screen at 200 m.", "soil": "MODEL unsealed-road saturation screen. Surfacing and bearing capacity override it."},
                compound_rules=[
                    compound("R17-C01", ["HeavyRainfall", "Flooding"], "critical", "Runoff overwhelms crossings and drainage."),
                    compound("R17-C02", ["HeavyRainfall", "SoilMoistureWet"], "critical", "Unsealed roads lose bearing capacity."),
                    compound("R17-C03", ["ExtremeWind", "DustStorm"], "critical", "Visibility loss affects vehicle safety."),
                    compound("R17-C04", ["Flooding", "SoilMoistureWet"], "critical", "A saturated subgrade plus inundation causes failure."),
                ],
                hard_limit_rules=[
                    {"variable": "visibility_m", "op": "<", "limit_key": "required_safe_driving_visibility_m", "decision": CRIT, "reason": "Visibility is below the safe-driving screen. Close affected access."},
                ],
                context_rules=[
                    rule("R17-H01", cond_all(("moving_floodwater_depth_m", ">=", 0.15)), CRIT, "Close access: moving floodwater is at or above 0.15 m.", True),
                    rule("R17-H02", cond_all(("road_or_crossing_washed_out", "==", True)), CRIT, "Close the road or crossing. It is washed out.", True),
                    rule("R17-H04", cond_all(("soil_saturation_pct", ">=", 99)), CRIT, "Critical unsealed-road screen at or above 99% saturation or visible pumping.", True),
                    rule("R17-H04B", cond_all(("soil_saturation_pct", ">=", 95)), REST, "Restrict heavy traffic on unsealed roads at or above 95% saturation."),
                ],
            ),
            "electricity": component(
                name="Farm Electricity & Power Systems",
                group="Farm infrastructure and equipment",
                summary="Energized equipment in water, loss of a critical load, and verified design wind are hard stops.",
                heat={"mode": "ambient"}, humidity_mode="disease", flood_mode="infrastructure", soil_mode="wet",
                limits={"wind_limit_kmh": 100, "gust_limit_kmh": 115},
                limit_provenance={"wind_limit_kmh": design_wind, "heat": "MANUFACTURER thermal rating. No universal ambient limit is applied as a hard stop."},
                compound_rules=[
                    compound("R18-C01", ["ExtremeWind", "WindGust"], "critical", "Line, pole, and solar-array structural loading."),
                    compound("R18-C02", ["HeavyRainfall", "Flooding"], "critical", "Water ingress and electrical isolation risk."),
                    compound("R18-C03", ["Heatwave", "SolarRadiation"], "strong", "Equipment thermal loading."),
                    compound("R18-C04", ["DustStorm", "Humidity"], "strong", "Contamination plus moisture increases tracking and fouling risk."),
                ],
                context_rules=[
                    rule("R18-H01", cond_all(("electrical_water_contact", "==", True), ("electrical_energized", "==", True)), CRIT, "Critical: isolate energized equipment that is in contact with water.", True),
                    rule("R18-H02", cond_all(("power_failure", "==", True), ("critical_load", "==", True)), CRIT, "Critical dependency: power has failed for poultry, cold storage, or irrigation.", True),
                    rule("R18-H03", cond_all(("design_wind_exceeded", "==", True)), CRIT, "Critical: forecast wind exceeds the verified pole, line, or array design wind.", True),
                ],
            ),
            "seed_storage": component(
                name="Seed & Agricultural Input Storage",
                group="Storage and post-harvest",
                summary="Seed and agrochemical lots are lost on flood contact. Humidity bands are the storage regime, not the crop-disease regime.",
                heat={"mode": "storage"}, humidity_mode="storage", flood_mode="infrastructure", soil_mode="wet",
                limits={"wind_limit_kmh": 80, "gust_limit_kmh": 92},
                limit_provenance={"rh_pct": "WEB_VERIFIED S19/S20. Seed equilibrium moisture overrides the generic RH band.", "flood": "MODEL any floodwater contact is critical for the affected lot."},
                compound_rules=[
                    compound("R19-C01", ["Humidity", "DewPoint"], "critical", "Condensation increases mould and packaging damage."),
                    compound("R19-C02", ["HeavyRainfall", "Flooding"], "critical", "Water ingress threatens inventory."),
                    compound("R19-C03", ["Heatwave", "Humidity"], "strong", "Warm humid storage accelerates deterioration."),
                ],
                context_rules=[
                    rule("R19-H01", cond_all(("stored_seed_or_input_floodwater_contact", "==", True)), CRIT, "Critical for the affected seed or input inventory. Isolate it and assess contamination.", True),
                    rule("R19-H02", cond_all(("regulated_agrochemical_storage_temperature_limit_exceeded", "==", True)), CRIT, "Critical: a regulated agrochemical storage temperature on the product label is exceeded.", True),
                    rule("R19-H03", cond_all(("rh_pct", ">=", 70)), REST, "Restrict hygroscopic seed and grain storage at or above 70% RH."),
                    rule("R19-H03B", cond_all(("rh_pct", ">=", 65)), CAUT, "Caution: storage relative humidity is in the 65-70% band."),
                ],
            ),
            "grain_storage": component(
                name="Crop / Grain Storage",
                group="Storage and post-harvest",
                summary="Long-term moisture limits differ by commodity. Flood contact and warm humid air are the other controlling hazards.",
                heat={"mode": "storage"}, humidity_mode="storage", flood_mode="infrastructure", soil_mode="wet",
                companions=["PowerFailure"],
                moisture_limits={"wheat": 13, "maize": 13, "rice": 13, "sorghum": 12.5, "sunflower": 9},
                limits={"wind_limit_kmh": 80, "gust_limit_kmh": 92},
                limit_provenance={"grain_moisture_pct": "WEB_VERIFIED S19 hot-region long-term guidance. Commodity and storage temperature override it.", "rh_pct": "WEB_VERIFIED S19/S20. Water activity below about 0.70 suppresses most fungal growth."},
                compound_rules=[
                    compound("R20-C01", ["Humidity", "DewPoint"], "critical", "Condensation and high equilibrium relative humidity increase fungal risk."),
                    compound("R20-C02", ["Heatwave", "Humidity"], "critical", "Warm, humid grain storage accelerates respiration and spoilage."),
                    compound("R20-C03", ["HeavyRainfall", "Flooding"], "critical", "Water ingress can destroy grain quality."),
                    compound("R20-C04", ["Heatwave", "PowerFailure"], "strong", "Aeration or drying systems may fail when they are most needed."),
                ],
                context_rules=[
                    rule("R20-H01", cond_all(("grain_floodwater_contact", "==", True)), CRIT, "Critical for the affected grain lot. Segregate, assess, or discard it under food-safety requirements.", True),
                    rule("R20-H02", cond_all(("long_term_storage", "==", True), ("grain_moisture_above_critical", "==", True)), CRIT, "Critical model screen: grain moisture is at least 2 percentage points above the commodity long-term limit.", True),
                    rule("R20-H02B", cond_all(("long_term_storage", "==", True), ("grain_moisture_above_limit", "==", True)), REST, "Restrict long-term storage: grain moisture is above the commodity safe-moisture limit."),
                    rule("R20-H03", cond_all(("rh_pct", ">=", 70)), REST, "Restrict grain storage at or above 70% RH."),
                    rule("R20-H03B", cond_all(("rh_pct", ">=", 65)), CAUT, "Caution: grain storage relative humidity is in the 65-70% band."),
                ],
            ),
            "cold_storage": component(
                name="Cold Storage & Refrigeration",
                group="Storage and post-harvest",
                summary="Commodity setpoint, backup power, and water on refrigeration electrics are mandatory configuration.",
                heat={"mode": "storage"}, humidity_mode="storage", flood_mode="infrastructure", soil_mode="wet",
                companions=["PowerFailure"],
                limits={"wind_limit_kmh": 90, "gust_limit_kmh": 104, "deviation_caution_c": 2, "deviation_critical_c": 5},
                limit_provenance={"product_temperature_deviation_c": "MODEL_DEFAULT. Deviation above 2 C is caution and above 5 C is critical unless the commodity tolerance is stricter."},
                compound_rules=[
                    compound("R21-C01", ["Heatwave", "PowerFailure"], "critical", "High ambient temperature accelerates product warming during an outage."),
                    compound("R21-C02", ["Humidity", "DewPoint"], "strong", "Condensation raises spoilage and icing risk."),
                    compound("R21-C03", ["HeavyRainfall", "Flooding"], "critical", "Water ingress threatens refrigeration and product."),
                    compound("R21-C04", ["Heatwave", "SolarRadiation"], "strong", "Building envelope and condenser load increase."),
                ],
                context_rules=[
                    rule("R21-H01", cond_all(("cold_store_power_failed", "==", True), ("backup_unavailable", "==", True)), CRIT, "Critical: cold-store power has failed and backup is unavailable.", True),
                    rule("R21-H02", cond_all(("product_temperature_deviation_c", ">", 5)), CRIT, "Critical model screen: product temperature has departed from setpoint by more than 5 C.", True),
                    rule("R21-H02B", cond_all(("product_temperature_deviation_c", ">", 2)), CAUT, "Prepare: product temperature has departed from setpoint by more than 2 C."),
                    rule("R21-H03", cond_all(("refrigeration_electrical_water_contact", "==", True)), CRIT, "Critical: isolate refrigeration electrics that are in contact with water and inspect them.", True),
                ],
            ),
            "post_harvest": component(
                name="Post-Harvest Processing",
                group="Storage and post-harvest",
                summary="Exposed drying stops in rain. High humidity, dust, and flood contact control processing and drying.",
                heat={"mode": "storage"}, humidity_mode="storage", flood_mode="infrastructure", soil_mode="wet",
                limits={"wind_limit_kmh": 70, "gust_limit_kmh": 80},
                limit_provenance={"drying": "WEB_VERIFIED S19. Commodity moisture target governs storage. Dryer psychrometrics override the ambient RH screen.", "dust": "WEB_VERIFIED S21."},
                compound_rules=[
                    compound("R22-C01", ["HeavyRainfall", "Humidity"], "critical", "Wet air and rainfall prevent drying and increase spoilage."),
                    compound("R22-C02", ["Humidity", "DewPoint"], "strong", "Condensation compromises drying and storage."),
                    compound("R22-C03", ["ExtremeWind", "DustStorm"], "critical", "Contamination and material loss."),
                    compound("R22-C04", ["Heatwave", "Humidity"], "strong", "Warm humid conditions accelerate deterioration."),
                ],
                context_rules=[
                    rule("R22-H01", cond_all(("exposed_drying_or_harvest_product", "==", True), ("active_rain", "==", True)), CRIT, "Critical for exposed drying or harvested product in the rain. Protect the product.", True),
                    rule("R22-H02", cond_all(("processed_food_or_feed_floodwater_contact", "==", True)), CRIT, "Critical for the affected processed food or feed lot.", True),
                    rule("R22-H03", cond_all(("exposed_drying_or_harvest_product", "==", True), ("rh_pct", ">=", 85)), CRIT, "Critical screen for exposed drying at or above 85% RH.", True),
                    rule("R22-H03B", cond_all(("rh_pct", ">=", 70)), REST, "Restrict natural drying and open storage at or above 70% RH."),
                ],
            ),
            "greenhouse": component(
                name="Greenhouse & Protected Cultivation Systems",
                group="Protected agriculture",
                summary="Open ventilation near 28 C. Structural wind is the verified design action, not a universal speed. Crop setpoints override the heat screen.",
                heat={"mode": "greenhouse", "t_on": 28, "t_crit": 35},
                humidity_mode="disease", flood_mode="infrastructure", soil_mode="both",
                limits={"wind_limit_kmh": 100, "gust_limit_kmh": 115, "raw_fraction": 0.5},
                limit_provenance={"greenhouse_temp_c": "WEB_VERIFIED S26/S30. Increase ventilation around 28 C and treat 30 C as a high heat concern unless the crop setpoint is lower.", "wind_limit_kmh": "WEB_VERIFIED S27. EN 13031 design wind is mandatory configuration. The 100 km/h value is only a screen."},
                compound_rules=[
                    compound("R23-C01", ["Heatwave", "SolarRadiation"], "critical", "Solar gain can rapidly raise internal temperature."),
                    compound("R23-C02", ["Heatwave", "Humidity"], "critical", "High temperature and humidity increase crop disease and physiological stress."),
                    compound("R23-C03", ["Humidity", "DewPoint"], "critical", "Condensation and leaf wetness increase disease risk."),
                    compound("R23-C04", ["ExtremeWind", "WindGust"], "critical", "Structural and cladding loading."),
                    compound("R23-C05", ["HeavyRainfall", "Flooding"], "critical", "Water ingress threatens roots, controls, and access."),
                    compound("R23-C06", ["Drought", "SoilMoistureDry"], "strong", "Protected crops remain irrigation dependent during drought.", [WATER]),
                ],
                context_rules=[
                    rule("R23-H01", cond_all(("greenhouse_temp_c", ">=", 30), ("cooling_ventilation_unavailable", "==", True)), CRIT, "Critical crop-heat alert: greenhouse temperature is at or above 30 C and cooling or ventilation is unavailable.", True),
                    rule("R23-H01B", cond_all(("greenhouse_temp_c", ">=", 30)), REST, "Restrict and increase cooling: greenhouse temperature is at or above 30 C."),
                    rule("R23-H01C", cond_all(("greenhouse_temp_c", ">=", 28)), CAUT, "Open or increase ventilation. Greenhouse temperature is around the 28 C trigger."),
                    rule("R23-H02", cond_all(("design_wind_exceeded", "==", True)), CRIT, "Critical structural alert: forecast wind has reached the verified greenhouse design wind.", True),
                    rule("R23-H03", cond_all(("greenhouse_electrical_water_contact", "==", True)), CRIT, "Critical: isolate greenhouse electrics that are in contact with water before re-entry.", True),
                    rule("R23-H04", cond_all(("rh_pct", ">=", 90)), REST, "Restrict and ventilate: relative humidity at or above 90% is a high disease and condensation screen."),
                ],
            ),
        },
    }


def main() -> None:
    catalogue = parse_catalogue(read_catalogue_text())
    _check_catalogue(catalogue)
    rules = build_rules()
    missing_rules = [cid for cid in EXPECTED_OVERALL if cid not in rules["components"]]
    if missing_rules:
        raise RuntimeError(f"Rules missing components: {missing_rules}")
    (ROOT / "catalogue_susceptibility.json").write_text(
        json.dumps(catalogue, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (ROOT / "rules.yaml").write_text(
        yaml.safe_dump(rules, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    phase_count = sum(
        len(phases)
        for component in catalogue["components"].values()
        for phases in component["profiles"].values()
    )
    rule_count = sum(
        len(cfg["context_rules"]) + len(cfg["compound_rules"]) + len(cfg["hard_limit_rules"])
        for cfg in rules["components"].values()
    )
    print(f"components={len(catalogue['components'])} phase_or_state_rows={phase_count} rules={rule_count}")


if __name__ == "__main__":
    main()
