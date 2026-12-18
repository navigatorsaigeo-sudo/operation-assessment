"""Vercel entrypoint. Serves the same dashboard routes as the local server."""

from flask import Flask, Response, request

import dashboard_server as server

app = Flask(__name__)


def _json(payload, code: int = 200):
    body = server.json.dumps(payload, ensure_ascii=False)
    return Response(
        body,
        status=code,
        mimetype="application/json",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/")
@app.get("/index.html")
def index():
    if not server.INDEX.exists():
        return _json({"error": "dashboard/index.html is missing"}, 500)
    return Response(
        server.INDEX.read_bytes(),
        mimetype="text/html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/irrigation")
@app.get("/irrigation.html")
def irrigation_page():
    if not server.IRRIGATION_INDEX.exists():
        return _json({"error": "dashboard/irrigation.html is missing"}, 500)
    return Response(
        server.IRRIGATION_INDEX.read_bytes(),
        mimetype="text/html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/bootstrap")
def bootstrap():
    return _json({
        "components": server._components(),
        "lambdas": server.ENGINE.lambdas,
        "weights": server.ENGINE.comp_weights,
    })


@app.get("/api/irrigation/bootstrap")
def irrigation_bootstrap():
    try:
        return _json(server.irrigation_bootstrap())
    except Exception as exc:
        return _json({"error": str(exc)}, 500)


@app.get("/api/components/<cid>")
def component(cid: str):
    cfg = server.ENGINE.components.get(cid)
    if cfg is None:
        return _json({"error": f"Unknown component: {cid}"}, 404)
    public = {key: value for key, value in cfg.items() if key != "profiles"}
    return _json({"id": cid, **public})


@app.post("/api/fetch")
def fetch():
    body = request.get_json(silent=True) or {}
    try:
        result = server.fetch_conditions(body.get("latitude"), body.get("longitude"))
    except Exception as exc:
        return _json({"error": str(exc)}, 400)
    return _json(result)


@app.post("/api/fetch/drought")
def fetch_drought():
    body = request.get_json(silent=True) or {}
    try:
        wait_s = body.get("wait_seconds", 20)
        return _json(server.fetch_drought_indexes(
            body.get("latitude"),
            body.get("longitude"),
            wait_seconds=float(wait_s if wait_s is not None else 20),
        ))
    except Exception as exc:
        return _json({"error": str(exc)}, 400)


@app.post("/api/irrigation/assess")
def irrigation_assess():
    body = request.get_json(silent=True) or {}
    try:
        return _json(server.assess_irrigation(body))
    except KeyError as exc:
        return _json({"error": str(exc)}, 404)
    except Exception as exc:
        return _json({"error": str(exc)}, 400)


@app.post("/api/evaluate")
def evaluate():
    body = request.get_json(silent=True) or {}
    cid = body.get("component_id")
    if not cid or cid not in server.ENGINE.components:
        return _json({"error": f"Unknown component: {cid}"}, 404)
    try:
        result = server.score_request(body)
    except KeyError:
        return _json({"error": f"Unknown component: {cid}"}, 404)
    except Exception as exc:
        return _json({"error": str(exc)}, 400)
    return _json(result)
