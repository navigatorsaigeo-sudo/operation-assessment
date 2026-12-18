#!/usr/bin/env python3
"""Local dashboard for scoring one agriculture component at a time."""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from decision_engine import HazardDecisionEngine
from fetch_live import fetch_conditions, fetch_drought_indexes
from irrigation_assessment import assess_irrigation, bootstrap_payload as irrigation_bootstrap

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "dashboard" / "index.html"
IRRIGATION_INDEX = ROOT / "dashboard" / "irrigation.html"
ENGINE = HazardDecisionEngine(ROOT / "rules.yaml", ROOT / "component_overrides.yaml")


def _components() -> list[dict]:
    items = []
    for cid, cfg in ENGINE.components.items():
        profiles = {}
        for name, phases in (cfg.get("profiles") or {}).items():
            profiles[name] = [
                {"id": phase_id, "label": phase.get("label", phase_id)}
                for phase_id, phase in phases.items()
            ]
        items.append({
            "id": cid,
            "name": cfg["name"],
            "group": cfg.get("group") or "Farm system",
            "crops": cfg.get("crops") or [],
            "reference_crop": cfg.get("reference_crop"),
            "profiles": profiles,
            "summary": cfg.get("summary") or "",
        })
    return items


WEATHER_KEYS = {
    "air_temp_c", "tmax_c", "tmin_c", "rh_pct", "rh_hours_above_90", "dew_point_c",
    "surface_temp_c", "wind_speed_kmh", "wind_gust_kmh", "rain_probability_pct",
    "rain_rate_mm_h", "rain_24h_mm", "visibility_m", "solar_mj_m2_day", "uv_index",
    "soil_saturation_pct", "available_water_fraction", "spi", "spei", "forecast_time",
}


def _clean(values: dict) -> tuple[dict, dict]:
    row: dict = {}
    context: dict = {}
    for key, value in (values or {}).items():
        if value is None or value == "":
            continue
        if key == "issue_time":
            context["issue_time"] = str(value)
        else:
            row[key] = value
    return row, context


def score_request(body: dict):
    cid = body.get("component_id")
    if not cid or cid not in ENGINE.components:
        raise KeyError(str(cid or ""))
    row, context = _clean(body.get("values") or {})
    if body.get("issue_time"):
        context["issue_time"] = str(body["issue_time"])
    days = body.get("forecast") or []
    if not isinstance(days, list) or not days:
        return ENGINE.evaluate_component(cid, row, context)
    try:
        index = int(body.get("day_index") or 0)
    except (TypeError, ValueError):
        index = 0
    days = [day for day in days[:15] if isinstance(day, dict)]
    if not days:
        return ENGINE.evaluate_component(cid, row, context)
    index = max(0, min(index, len(days) - 1))
    summaries = []
    chosen = None
    for position, day in enumerate(days):
        merged = dict(row)
        if position == index:
            if not merged.get("forecast_time") and day.get("forecast_time"):
                merged["forecast_time"] = day["forecast_time"]
        else:
            for key in WEATHER_KEYS:
                merged.pop(key, None)
            for key, value in day.items():
                if key in WEATHER_KEYS and value is not None and value != "":
                    merged[key] = value
        result = ENGINE.evaluate_component(cid, merged, context)
        trigger = result.get("primary_trigger") or {}
        summaries.append({
            "forecast_time": result.get("forecast_time") or day.get("forecast_time"),
            "final_decision": result["final_decision"],
            "final_score": result["final_score"],
            "forecast_use": result.get("forecast_use"),
            "tmax_c": (result.get("derived") or {}).get("tmax_c"),
            "primary": trigger.get("name"),
        })
        if position == index:
            chosen = result
    return {"result": chosen, "days": summaries}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _json(self, code: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _html(self, path: Path) -> None:
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = unquote(urlparse(self.path).path)
        if path in {"/", "/index.html"}:
            if not INDEX.exists():
                self._json(500, {"error": "dashboard/index.html is missing"})
                return
            self._html(INDEX)
            return
        if path in {"/irrigation", "/irrigation.html"}:
            if not IRRIGATION_INDEX.exists():
                self._json(500, {"error": "dashboard/irrigation.html is missing"})
                return
            self._html(IRRIGATION_INDEX)
            return
        if path == "/api/bootstrap":
            self._json(200, {
                "components": _components(),
                "lambdas": ENGINE.lambdas,
                "weights": ENGINE.comp_weights,
            })
            return
        if path == "/api/irrigation/bootstrap":
            try:
                self._json(200, irrigation_bootstrap())
            except Exception as exc:
                self._json(500, {"error": str(exc)})
            return
        prefix = "/api/components/"
        if path.startswith(prefix):
            cid = path[len(prefix):]
            cfg = ENGINE.components.get(cid)
            if cfg is None:
                self._json(404, {"error": f"Unknown component: {cid}"})
                return
            public = {key: value for key, value in cfg.items() if key != "profiles"}
            self._json(200, {"id": cid, **public})
            return
        self._json(404, {"error": "Not found"})

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 1_000_000:
            self._json(413, {"error": "Request too large"})
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except json.JSONDecodeError:
            self._json(400, {"error": "Body must be JSON"})
            return None

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/fetch":
            body = self._read_json()
            if body is None:
                return
            try:
                result = fetch_conditions(body.get("latitude"), body.get("longitude"))
                self._json(200, result)
            except Exception as exc:
                self._json(400, {"error": str(exc)})
            return
        if path == "/api/fetch/drought":
            body = self._read_json()
            if body is None:
                return
            try:
                wait_s = body.get("wait_seconds", 20)
                result = fetch_drought_indexes(
                    body.get("latitude"),
                    body.get("longitude"),
                    wait_seconds=float(wait_s if wait_s is not None else 20),
                )
                self._json(200, result)
            except Exception as exc:
                self._json(400, {"error": str(exc)})
            return
        if path == "/api/irrigation/assess":
            body = self._read_json()
            if body is None:
                return
            try:
                self._json(200, assess_irrigation(body))
            except KeyError as exc:
                self._json(404, {"error": str(exc)})
            except Exception as exc:
                self._json(400, {"error": str(exc)})
            return
        if path != "/api/evaluate":
            self._json(404, {"error": "Not found"})
            return
        body = self._read_json()
        if body is None:
            return
        try:
            cid = body.get("component_id")
            if not cid or cid not in ENGINE.components:
                self._json(404, {"error": f"Unknown component: {cid}"})
                return
            self._json(200, score_request(body))
        except Exception as exc:
            self._json(400, {"error": str(exc)})


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Dashboard at http://127.0.0.1:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped")


if __name__ == "__main__":
    main()
