#!/usr/bin/env python3
"""Irrigation water-balance assessment — separate from the hazard engine."""

from pathlib import Path
import sys

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from irrigation_assessment import assess_irrigation, bootstrap_payload, load_library


def _days(rain, et0, theta=0.24):
    base = [
        {
            "date": f"2026-03-{i:02d}",
            "rain_mm": rain,
            "et0_mm": et0,
            "solar_mj_m2_day": 18.0,
            "uv_index_max": 7.0,
            "soil_moisture_m3m3": theta,
            "soil_moisture_source": "forecast",
        }
        for i in range(1, 15)
    ]
    return base


def test_bootstrap_lists_crops_and_soils():
    payload = bootstrap_payload()
    assert any(item["id"] == "wheat" for item in payload["crops"])
    assert any(item["id"] == "loam" for item in payload["soils"])
    assert "forecast" in payload["method"].lower()


def test_dry_spell_triggers_irrigation_on_sensitive_phase():
    result = assess_irrigation({
        "crop_id": "wheat",
        "phase": "flowering",
        "soil_id": "loam",
        "application_efficiency": 0.7,
        "latitude": 31.52,
        "longitude": 74.36,
        "days": _days(rain=0.0, et0=5.5, theta=0.18),
    })
    assert result["sensitive_phase"] is True
    assert result["soil_moisture_source"] == "forecast"
    assert result["forecast_soil_confidence"] < 1.0
    levels = {row["alert"]["level"] for row in result["days"]}
    assert levels & {"PREPARE", "IRRIGATE", "CRITICAL"}
    assert result["summary"]["level"] in {"PREPARE", "IRRIGATE", "CRITICAL"}
    assert "forecast" in result["forecast_disclaimer"].lower()


def test_wet_spell_pauses_irrigation():
    result = assess_irrigation({
        "crop_id": "wheat",
        "phase": "vegetative",
        "soil_id": "loam",
        "application_efficiency": 0.7,
        "measured_available_water_fraction": 0.95,
        "latitude": 31.52,
        "longitude": 74.36,
        "days": _days(rain=18.0, et0=3.0, theta=0.29),
    })
    assert result["soil_moisture_source"] == "measured"
    assert result["forecast_soil_confidence"] == 1.0
    levels = [row["alert"]["level"] for row in result["days"]]
    assert "EXCESS" in levels or "MONITOR" in levels or "NORMAL" in levels
    assert result["summary"]["level"] != "CRITICAL"


def test_worked_example_unmet_demand_shape():
    # Doc example shape: ETc 42, Pe 18, usable storage 10 → unmet 14 over a period.
    # Here one dry day with high ETc and little rain should produce positive unmet demand.
    result = assess_irrigation({
        "crop_id": "maize",
        "phase": "silking",
        "soil_id": "sandy_loam",
        "application_efficiency": 0.7,
        "measured_available_water_fraction": 0.55,
        "latitude": 31.52,
        "longitude": 74.36,
        "days": [{
            "date": "2026-07-01",
            "rain_mm": 2.0,
            "et0_mm": 7.0,
            "solar_mj_m2_day": 24.0,
            "uv_index_max": 9.0,
            "soil_moisture_m3m3": 0.16,
            "soil_moisture_source": "measured",
        }],
    })
    day = result["days"][0]
    assert day["etc_mm"] > day["effective_rain_mm"]
    assert day["unmet_demand_mm"] >= 0
    assert day["solar_mj_m2_day"] == 24.0
    assert day["uv_index_max"] == 9.0
    # Solar/UV are context only — changing them must not be required for unmet math.
    if day["alert"]["recommend_irrigation"]:
        assert day["gross_irrigation_mm"] >= day["net_irrigation_mm"]
        assert abs(day["gross_volume_m3_per_ha"] - day["gross_irrigation_mm"] * 10) < 1


def test_library_has_fao_crops():
    lib = load_library()
    for crop_id in ("wheat", "maize", "rice", "cotton", "tomato", "potato"):
        assert crop_id in lib["crops"]
        assert "kc" in lib["crops"][crop_id]


if __name__ == "__main__":
    test_bootstrap_lists_crops_and_soils()
    test_dry_spell_triggers_irrigation_on_sensitive_phase()
    test_wet_spell_pauses_irrigation()
    test_worked_example_unmet_demand_shape()
    test_library_has_fao_crops()
    print("ok")
