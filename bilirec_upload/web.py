"""Dashboard routes and client-facing representations of queued jobs."""

import json
import threading
import time
from pathlib import Path

from flask import Flask, Response, abort, request, send_file

from . import accounts, bili, media, webconfig, webhook
from .engine import safe_error
from .profiles import DEFAULTS, validate


def public(job, jid=None):
    info = dict(job)
    info["cover"] = f"/api/jobs/{jid}/cover" if jid and job["cover"] else ""
    info["parts"] = [dict(p, path=Path(p["path"]).name) for p in job["parts"]]
    return info


def create_app(engine, port=2366, *, web=None):
    web = web or webconfig.WebConfig(port=port)
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 65536
    accounts.register(app, engine)
    webhook.register(app, engine, web.port, web.callback_host)
    trial = threading.Lock()

    app.before_request(web.guard)

    @app.after_request
    def security(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = (
            "private, max-age=300"
            if web.password is None and response.mimetype == "image/jpeg"
            else "no-store"
        )
        return response

    @app.get("/")
    def home():
        return app.send_static_file("index.html")

    @app.get("/api/state")
    def state():
        cfgs = engine.settings()
        rooms = [
            dict(
                room,
                config=cfgs.get(rid, (DEFAULTS,))[0],
                since=cfgs[rid][1] if rid in cfgs else None,
            )
            for rid, room in engine.rooms.items()
        ]
        with engine.lock:
            jobs = [
                dict(
                    id=row["id"],
                    room=row["room"],
                    start=row["start"],
                    status=row["status"],
                    detail=row["detail"],
                    **public(json.loads(row["info"]), row["id"]),
                )
                for row in engine.db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 100")
            ]
        return dict(
            rooms=rooms,
            jobs=jobs,
            accounts=engine.accounts.list(),
            synced=engine.synced,
            error=engine.error,
            publish=engine.publish,
        )

    @app.post("/api/rooms/<int:rid>")
    def configure(rid):
        if rid not in engine.rooms and rid not in engine.settings():
            abort(404)
        try:
            engine.save(rid, request.json)
            return {"ok": True}
        except Exception as exc:
            return {"error": safe_error(exc)}, 400

    @app.post("/api/rooms/<int:rid>/trial")
    def history(rid):
        if rid not in engine.rooms:
            abort(404)
        if not trial.acquire(blocking=False):
            return {"error": "已有试算任务正在运行"}, 409
        try:
            cfg = validate(request.json)
            parts = list(media.scan(engine.root, {rid: 0}))
            groups = list(media.groups(parts, cfg["wait"] * 60))
            if groups and (
                engine.rooms[rid]["isRecording"]
                or engine.rooms[rid]["isStreaming"]
                or max(p["end"] for p in groups[-1]) + cfg["wait"] * 60 > time.time()
            ):
                groups.pop()
            return {
                "jobs": [
                    public(engine.plan(rid, cfg, g, historical=True)) for g in groups[-3:][::-1]
                ]
            }
        except Exception as exc:
            return {"error": safe_error(exc)}, 400
        finally:
            trial.release()

    @app.get("/api/rooms/<int:rid>/<kind>")
    def picture(rid, kind):
        if kind not in ("thumbnail", "avatar") or rid not in engine.rooms:
            abort(404)
        try:
            return Response(engine.picture(rid, kind), mimetype="image/jpeg")
        except Exception:
            abort(404)

    @app.get("/api/jobs/<int:jid>/cover")
    def cover(jid):
        with engine.lock:
            row = engine.db.execute("SELECT info FROM jobs WHERE id=?", (jid,)).fetchone()
        if not row or not (path := json.loads(row[0])["cover"]):
            abort(404)
        return send_file(path, mimetype="image/jpeg")

    @app.get("/api/seasons")
    def seasons():
        try:
            return {
                "rows": bili.Creator(engine.accounts.path(request.args.get("account"))).seasons()
            }
        except Exception as exc:
            return {"error": "无法读取合集，请检查 biliup 登录。" + safe_error(exc)}, 502

    @app.post("/api/refresh")
    def refresh():
        engine.wake.set()
        return {"ok": True}

    return app
