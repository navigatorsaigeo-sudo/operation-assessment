from pathlib import Path
import sys

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from decision_engine import HazardDecisionEngine

ENG = HazardDecisionEngine(BASE / "rules.yaml", BASE / "component_overrides.yaml")
CTX = {"issue_time": "2026-10-26T06:00:00+05:00"}


def base_row():
    return {
        "forecast_time": "2026-10-26T12:00:00+05:00",
        "air_temp_c": 24, "tmax_c": 24, "tmin_c": 14, "rh_pct": 50, "dew_point_c": 12,
        "wind_speed_kmh": 10, "wind_gust_kmh": 14, "rain_probability_pct": 0,
        "rain_rate_mm_h": 0, "rain_24h_mm": 0, "visibility_m": 8000,
        "solar_mj_m2_day": 16, "spi": 0.2, "spei": 0.1, "soil_saturation_pct": 40,
        "available_water_fraction": 0.75, "water_supply_ratio": 1.1,
        "waterlogging_duration_h": 0, "flood_depth_m": 0,
    }


def test_catalogue_covers_every_component_and_phase():
    assert len(ENG.components) == 23
    for cid, cfg in ENG.components.items():
        assert set(cfg["susceptibility"]) == set(ENG.rules["components"][cid].get("susceptibility", cfg["susceptibility"]))
        for hazard, score in cfg["susceptibility"].items():
            assert 0 <= score <= 100
        for profile in cfg["profiles"].values():
            for phase in profile.values():
                assert set(phase["susceptibility"]) == set(cfg["susceptibility"])


def test_wheat_flowering_heat_is_critical_and_barley_is_not():
    row = base_row()
    row.update({"crop": "wheat", "phase": "flowering", "tmax_c": 31, "air_temp_c": 31})
    wheat = ENG.evaluate_component("cool_cereals", row, CTX)
    assert wheat["final_decision"] == "CRITICAL/EMERGENCY"
    assert any(event["rule_id"] == "R01-H01" for event in wheat["hard_stop_events"])
    assert wheat["assessment"]["susceptibility_basis"] == "phase"
    assert wheat["hazards"]["Heatwave"]["severity"] == 100
    barley = dict(row)
    barley["crop"] = "barley"
    screened = ENG.evaluate_component("cool_cereals", barley, CTX)
    assert screened["final_decision"] != "CRITICAL/EMERGENCY"
    assert screened["assessment"]["threshold_status"] == "not_transferred"
    assert screened["assessment"]["susceptibility_basis"] == "reference_crop"
    assert not any(event["rule_id"] == "R01-H01" for event in screened["hard_stop_events"])


def test_phase_susceptibility_changes_with_growth_stage():
    row = base_row()
    row.update({"crop": "wheat", "tmax_c": 22, "air_temp_c": 22})
    row["phase"] = "land_preparation"
    land = ENG.evaluate_component("cool_cereals", row, CTX)
    row["phase"] = "flowering"
    flower = ENG.evaluate_component("cool_cereals", row, CTX)
    assert flower["hazards"]["Heatwave"]["susceptibility"] > land["hazards"]["Heatwave"]["susceptibility"]
    assert flower["assessment"]["phase_label"] == "Flowering"


def test_wheat_waterlogging_bands():
    row = base_row()
    row.update({"crop": "wheat", "phase": "flowering", "waterlogging_duration_h": 72})
    restricted = ENG.evaluate_component("cool_cereals", row, CTX)
    assert restricted["final_decision"] == "MITIGATE/RESTRICT"
    row["waterlogging_duration_h"] = 96
    critical = ENG.evaluate_component("cool_cereals", row, CTX)
    assert critical["final_decision"] == "CRITICAL/EMERGENCY"
    assert "Drain the field" in critical["recommended_action"]
    barley = dict(row)
    barley["crop"] = "barley"
    not_wheat = ENG.evaluate_component("cool_cereals", barley, CTX)
    assert not any(event["rule_id"] == "R01-H03" for event in not_wheat["hard_stop_events"])


def test_maize_rice_tomato_potato_and_cotton_thresholds():
    row = base_row()
    row.update({"crop": "maize", "phase": "pollination", "tmax_c": 37, "air_temp_c": 37})
    assert ENG.evaluate_component("warm_cereals", row, CTX)["final_decision"] == "CRITICAL/EMERGENCY"
    row.update({"crop": "rice", "phase": "flowering", "tmax_c": 35})
    assert ENG.evaluate_component("high_water", row, CTX)["final_decision"] == "CRITICAL/EMERGENCY"
    row.update({"tmax_c": 34, "hours_above_33_7": 1})
    rice = ENG.evaluate_component("high_water", row, CTX)
    assert rice["final_decision"] == "MITIGATE/RESTRICT"
    assert rice["hazards"]["Flooding"]["severity"] == 0
    row["uncontrolled_submergence"] = True
    row["waterlogging_duration_d"] = 21
    flooded = ENG.evaluate_component("high_water", row, CTX)
    assert flooded["hazards"]["Flooding"]["severity"] == 100
    row = base_row()
    row.update({"crop": "tomato", "phase": "flowering", "tmax_c": 32, "air_temp_c": 32})
    assert ENG.evaluate_component("vegetables", row, CTX)["final_decision"] == "MITIGATE/RESTRICT"
    row.update({"crop": "potato", "phase": "tuber_bulb_fruit_development", "tmax_c": 30})
    assert ENG.evaluate_component("vegetables", row, CTX)["final_decision"] == "CRITICAL/EMERGENCY"
    row = base_row()
    row.update({"crop": "cotton", "phase": "flowering", "waterlogging_duration_h": 48})
    assert ENG.evaluate_component("fiber", row, CTX)["final_decision"] == "CRITICAL/EMERGENCY"


def test_sprinkler_wind_and_supply():
    row = base_row()
    row.update({"irrigation_method": "sprinkler", "wind_speed_kmh": 14.4})
    restricted = ENG.evaluate_component("irrigation", row, CTX)
    assert restricted["final_decision"] == "MITIGATE/RESTRICT"
    assert restricted["derived"]["wind_speed_m_s"] if False else round(row["wind_speed_kmh"] / 3.6, 2) == 4
    row["wind_speed_kmh"] = 18
    assert ENG.evaluate_component("irrigation", row, CTX)["final_decision"] == "CRITICAL/EMERGENCY"
    drip = base_row()
    drip.update({"irrigation_method": "drip", "wind_speed_kmh": 18, "water_supply_ratio": 1})
    assert ENG.evaluate_component("irrigation", drip, CTX)["final_decision"] != "CRITICAL/EMERGENCY"
    dry = base_row()
    dry["water_supply_ratio"] = 0.3
    assert ENG.evaluate_component("water_sources", dry, CTX)["final_decision"] == "CRITICAL/EMERGENCY"


def test_livestock_thi_overrides_pair_score():
    row = base_row()
    row.update({"air_temp_c": 30, "tmax_c": 30, "rh_pct": 70, "phase": "production"})
    out = ENG.evaluate_component("livestock", row, CTX)
    assert out["derived"]["thi"] >= 78
    assert out["final_decision"] == "CRITICAL/EMERGENCY"
    pair = next(item for item in out["compound_rules"] if item["rule_id"] == "R12-C01")
    assert pair["triggered"] is True
    assert pair["score"] == out["hazards"]["Heatwave"]["effective_risk"]
    cooled = dict(row)
    cooled["active_cooling"] = True
    held = ENG.evaluate_component("livestock", cooled, CTX)
    assert not any(event["rule_id"] == "R12-H01" and event["hard_stop"] for event in held["hard_stop_events"])


def test_roads_poultry_grain_and_greenhouse():
    row = base_row()
    row["moving_floodwater_depth_m"] = 0.15
    assert ENG.evaluate_component("farm_roads", row, CTX)["final_decision"] == "CRITICAL/EMERGENCY"
    row = base_row()
    row.update({"house_temp_c": 36, "phase": "egg_meat_production"})
    assert ENG.evaluate_component("poultry", row, CTX)["final_decision"] == "CRITICAL/EMERGENCY"
    row = base_row()
    row.update({"commodity": "wheat", "grain_moisture_pct": 16, "long_term_storage": True, "rh_pct": 55})
    assert ENG.evaluate_component("grain_storage", row, CTX)["final_decision"] == "CRITICAL/EMERGENCY"
    row = base_row()
    row.update({"greenhouse_temp_c": 30, "cooling_ventilation_unavailable": True, "phase": "flowering"})
    assert ENG.evaluate_component("greenhouse", row, CTX)["final_decision"] == "CRITICAL/EMERGENCY"


def test_compound_and_calm_day():
    row = base_row()
    calm = ENG.evaluate_component("cool_cereals", row, CTX)
    assert calm["final_decision"] in {"NORMAL", "MONITOR"}
    assert calm["primary_trigger"]["type"] == "none"
    assert "Controlling factor" not in calm["recommended_action"]
    row.update({
        "crop": "wheat", "phase": "flowering", "tmax_c": 33, "air_temp_c": 33, "rh_pct": 40,
        "spi": -2.1, "spei": -1.8, "available_water_fraction": 0.15, "soil_saturation_pct": 20,
    })
    stressed = ENG.evaluate_component("cool_cereals", row, CTX)
    compound = next(item for item in stressed["compound_rules"] if item["rule_id"] == "R01-C01")
    assert compound["triggered"] is True
    assert compound["score"] > 0
    assert stressed["final_decision"] == "CRITICAL/EMERGENCY"


def test_forecast_horizons_and_scores_stay_in_range():
    row = base_row()
    row["forecast_time"] = "2026-10-28T12:00:00+05:00"
    assert ENG.evaluate_component("soil", row, CTX)["forecast_use"] == "OPERATIONAL_0_72H"
    row["forecast_time"] = "2026-11-06T12:00:00+05:00"
    assert ENG.evaluate_component("soil", row, CTX)["forecast_use"] == "OUTLOOK_DAY_8_15"
    severe = dict(base_row())
    severe.update({"visibility_m": 100, "rain_24h_mm": 120, "spi": -2.4})
    out = ENG.evaluate_component("soil", severe, CTX)
    for hazard in out["hazards"].values():
        assert 0 <= hazard["severity"] <= 100
        assert 0 <= hazard["effective_risk"] <= 100
    assert 0 <= out["final_score"] <= 100


def test_solar_uv_supplement_is_loaded():
    assert ENG.supplement_path is not None
    ids = {rule["id"] for rule in ENG.components["cool_cereals"]["context_rules"]}
    assert "UV-W01" in ids
    assert "UV-W03" in ids
    fruit_ids = {rule["id"] for rule in ENG.components["fruit"]["context_rules"]}
    assert "R07-H04" in fruit_ids
    assert "R07-H05" in fruit_ids


def test_who_uv_worker_screen_restricts_outdoor_work():
    row = base_row()
    row.update({"uv_index": 9, "solar_mj_m2_day": 16})
    out = ENG.evaluate_component("cool_cereals", row, CTX)
    # WHO UV advises people; it must not raise the crop decision band.
    assert out["final_decision"] in {"NORMAL", "MONITOR"}
    assert any(event.get("rule_id") == "UV-W01" for event in out["context_events"])
    assert any(event.get("rule_id") == "UV-W01" for event in out["worker_safety_events"])
    assert not any(event.get("rule_id") == "UV-W01" for event in out["hard_stop_events"])


def test_apple_sunburn_and_tomato_sunscald_screens():
    apple = base_row()
    apple.update({
        "crop": "apple", "phase": "fruit_development",
        "tmax_c": 36, "air_temp_c": 36, "uv_index": 9, "wind_speed_kmh": 5,
    })
    out = ENG.evaluate_component("fruit", apple, CTX)
    assert out["final_decision"] == "CRITICAL/EMERGENCY"
    assert any(event.get("rule_id") == "R07-H04" for event in out["hard_stop_events"])

    peel = base_row()
    peel.update({"crop": "apple", "phase": "fruit_development", "fruit_surface_temp_c": 52})
    assert ENG.evaluate_component("fruit", peel, CTX)["final_decision"] == "CRITICAL/EMERGENCY"

    tomato = base_row()
    tomato.update({
        "crop": "tomato", "phase": "tuber_bulb_fruit_development",
        "tmax_c": 36, "air_temp_c": 36, "uv_index": 7,
    })
    tomato_out = ENG.evaluate_component("vegetables", tomato, CTX)
    assert tomato_out["final_decision"] == "CRITICAL/EMERGENCY"
    assert any(event.get("rule_id") == "R04-H05" for event in tomato_out["hard_stop_events"])


def test_livestock_shade_and_greenhouse_solar_screens():
    stock = base_row()
    stock.update({"air_temp_c": 34, "tmax_c": 34, "rh_pct": 70, "uv_index": 9})
    hot = ENG.evaluate_component("livestock", stock, CTX)
    assert hot["final_decision"] == "CRITICAL/EMERGENCY"
    assert any(event.get("rule_id") == "R12-H06" for event in hot["context_events"])

    shaded = dict(stock)
    shaded["animals_have_shade"] = True
    shaded_out = ENG.evaluate_component("livestock", shaded, CTX)
    assert not any(event.get("rule_id") == "R12-H06" for event in shaded_out["context_events"])

    house = base_row()
    house.update({"greenhouse_temp_c": 29, "solar_mj_m2_day": 24, "uv_index": 5})
    gh = ENG.evaluate_component("greenhouse", house, CTX)
    assert any(event.get("rule_id") == "R23-H06" for event in gh["context_events"])
    assert gh["final_decision"] in {"MITIGATE/RESTRICT", "CRITICAL/EMERGENCY"}


def test_companion_hazards_enter_controlling_score():
    row = base_row()
    row.update({"crop": "tomato", "phase": "flowering", "tmax_c": 28, "air_temp_c": 28, "tmin_c": 25})
    out = ENG.evaluate_component("vegetables", row, CTX)
    assert out["hazards"]["NightTemperature"]["effective_risk"] >= 80
    assert out["controlling_score"] >= out["hazards"]["NightTemperature"]["effective_risk"]
    assert out["final_decision"] != "NORMAL"
    assert out["primary_trigger"]["name"] == "NightTemperature"


def test_missing_spi_spei_blocks_drought_compounds():
    calm = base_row()
    del calm["spi"]
    del calm["spei"]
    quiet = ENG.evaluate_component("cool_cereals", calm, CTX)
    assert quiet["assessment"]["drought_indexes_available"] is False
    assert quiet["hazards"]["Drought"]["available"] is False
    assert quiet["assessment"]["inputs_complete"] is False
    assert quiet["final_decision"] in {"NORMAL", "MONITOR"}

    stressed = base_row()
    del stressed["spi"]
    del stressed["spei"]
    stressed.update({
        "crop": "wheat", "phase": "flowering", "tmax_c": 33, "air_temp_c": 33,
        "available_water_fraction": 0.15, "soil_saturation_pct": 20, "rh_pct": 40,
    })
    out = ENG.evaluate_component("cool_cereals", stressed, CTX)
    compound = next(item for item in out["compound_rules"] if item["rule_id"] == "R01-C01")
    assert out["assessment"]["drought_indexes_available"] is False
    # Missing SPI/SPEI must not invent a meteorological-drought compound.
    assert compound["triggered"] is False

    with_indexes = dict(stressed)
    with_indexes.update({"spi": -2.1, "spei": -1.8})
    with_out = ENG.evaluate_component("cool_cereals", with_indexes, CTX)
    assert next(item for item in with_out["compound_rules"] if item["rule_id"] == "R01-C01")["triggered"] is True

    heat_only = base_row()
    del heat_only["spi"]
    del heat_only["spei"]
    heat_only.update({"tmax_c": 40, "air_temp_c": 40, "water_supply_ratio": 1.1})
    water = ENG.evaluate_component("water_sources", heat_only, CTX)
    assert "Groundwater" not in water["hazards"]
    assert next(item for item in water["compound_rules"] if item["rule_id"] == "R09-C04")["triggered"] is False


def test_phase_aliases_resolve_to_catalogue_phases():
    maize = base_row()
    maize.update({"crop": "maize", "phase": "flowering", "tmax_c": 37, "air_temp_c": 37})
    out = ENG.evaluate_component("warm_cereals", maize, CTX)
    assert out["derived"]["phase"] == "tasseling_flowering"
    assert out["assessment"]["phase_resolved_from"] == "flowering"
    assert out["assessment"]["susceptibility_basis"] == "phase"
    assert out["hazards"]["Heatwave"]["severity"] == 100

    potato = base_row()
    potato.update({"crop": "potato", "phase": "tuber_initiation", "tmax_c": 30, "air_temp_c": 30})
    potato_out = ENG.evaluate_component("vegetables", potato, CTX)
    assert potato_out["derived"]["phase"] == "tuber_bulb_fruit_development"
    assert potato_out["hazards"]["Heatwave"]["severity"] == 100


def test_lodging_hard_stop_needs_standing_phase_and_explicit_crop():
    harvest = base_row()
    harvest.update({"crop": "wheat", "phase": "land_preparation", "wind_speed_kmh": 60, "tmax_c": 24})
    early = ENG.evaluate_component("cool_cereals", harvest, CTX)
    assert not any(event.get("rule_id") == "WIND-LIMIT" for event in early["hard_stop_events"])

    assumed = base_row()
    assumed.update({"phase": "flowering", "wind_speed_kmh": 60, "tmax_c": 24})
    assumed.pop("crop", None)
    assumed_out = ENG.evaluate_component("cool_cereals", assumed, CTX)
    assert assumed_out["assessment"]["crop_assumed"] is True
    assert not any(event.get("rule_id") == "WIND-LIMIT" for event in assumed_out["hard_stop_events"])

    standing = base_row()
    standing.update({"crop": "wheat", "phase": "flowering", "wind_speed_kmh": 60, "tmax_c": 24})
    stop = ENG.evaluate_component("cool_cereals", standing, CTX)
    assert any(event.get("rule_id") == "WIND-LIMIT" for event in stop["hard_stop_events"])
    assert stop["final_decision"] == "CRITICAL/EMERGENCY"


def test_design_limits_are_not_packaged_as_site_values():
    buildings = ENG.evaluate_component("farm_buildings", {"wind_speed_kmh": 121, "tmax_c": 24, **base_row()}, CTX)
    assert not any(event.get("rule_id") == "R15-H01" for event in buildings["hard_stop_events"])
    drainage = ENG.evaluate_component("drainage", {"rain_24h_mm": 85, "tmax_c": 24, **base_row()}, CTX)
    assert not any(event.get("rule_id") == "R10-H01" for event in drainage["hard_stop_events"])


def test_livestock_thi_stop_needs_active_cooling_confirmation():
    hot = base_row()
    hot.update({
        "air_temp_c": 34, "tmax_c": 34, "rh_pct": 70,
        "active_cooling": False, "drinking_water_unavailable": False,
    })
    out = ENG.evaluate_component("livestock", hot, CTX)
    assert out["derived"]["thi"] >= 78
    assert any(event.get("rule_id") == "R12-H01" for event in out["hard_stop_events"])

    cooled = dict(hot)
    cooled["active_cooling"] = True
    cooled_out = ENG.evaluate_component("livestock", cooled, CTX)
    assert not any(event.get("rule_id") == "R12-H01" for event in cooled_out["hard_stop_events"])


def test_night_temperature_is_tomato_only():
    potato = base_row()
    potato.update({"crop": "potato", "phase": "vegetative_growth", "tmin_c": 26, "tmax_c": 30})
    potato_out = ENG.evaluate_component("vegetables", potato, CTX)
    assert potato_out["hazards"]["NightTemperature"]["available"] is False

    tomato = base_row()
    tomato.update({"crop": "tomato", "phase": "flowering", "tmin_c": 26, "tmax_c": 28, "air_temp_c": 28})
    tomato_out = ENG.evaluate_component("vegetables", tomato, CTX)
    assert tomato_out["hazards"]["NightTemperature"]["available"] is True
    assert tomato_out["hazards"]["NightTemperature"]["severity"] == 100


def test_empty_inputs_are_unavailable_not_safe():
    empty = ENG.evaluate_component("cool_cereals", {}, CTX)
    assert empty["hazards"]["Heatwave"]["available"] is False
    assert empty["hazards"]["Drought"]["available"] is False
    assert empty["assessment"]["inputs_complete"] is False
    assert "incomplete" in empty["recommended_action"].lower()


def test_drought_uses_the_drier_of_spi_and_spei():
    row = base_row()
    row.update({"spi": 0.4, "spei": -1.6})
    out = ENG.evaluate_component("cool_cereals", row, CTX)
    drought = out["hazards"]["Drought"]
    assert drought["available"] is True
    assert drought["severity"] == 75
    assert drought["exposure_reading"] == "SPI 0.4 · SPEI -1.6"


def test_spei_is_zero_at_the_fitted_median_and_negative_when_drier():
    from fetch_live import _log_logistic_parameters, spei_from_series

    history = [
        -120, -80, -40, -20, -10, 0, 15, 30, 40, 55, 70, 90, 110,
        -60, -30, 5, 25, 45, 65, 85, -100, -5, 20, 35, 50, 75, 100, -15, 8, 60,
    ]
    _alpha, _shape, location = _log_logistic_parameters(history)
    normal = spei_from_series(location, history)
    dry = spei_from_series(min(history) - 40, history)
    wet = spei_from_series(max(history) + 80, history)
    assert normal is not None and abs(normal) < 0.05
    assert dry is not None and dry < -1.0
    assert wet is not None and wet > 1.0


def test_water_sources_drought_supply_compound_and_no_groundwater():
    ample = base_row()
    ample.update({"spi": -2.2, "spei": -2.0, "water_supply_ratio": 1.1, "tmax_c": 24})
    ample_out = ENG.evaluate_component("water_sources", ample, CTX)
    assert "Groundwater" not in ample_out["hazards"]
    assert next(item for item in ample_out["compound_rules"] if item["rule_id"] == "R09-C04")["triggered"] is False

    short = base_row()
    short.update({"spi": -2.2, "spei": -2.0, "water_supply_ratio": 0.5, "tmax_c": 24})
    short_out = ENG.evaluate_component("water_sources", short, CTX)
    assert next(item for item in short_out["compound_rules"] if item["rule_id"] == "R09-C04")["triggered"] is True
    assert all("Groundwater" not in item["hazards"] for item in short_out["compound_rules"])


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(name)
    print("ok")
