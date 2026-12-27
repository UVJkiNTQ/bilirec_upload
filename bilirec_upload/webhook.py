"""Loopback Brec v3 notifications wake the canonical room/file scan."""

import os
import re
import secrets
import threading
import time
from collections import OrderedDict

from flask import abort, request

EVENTS = {
    "webhook.test",
    "stream.started",
    "stream.ended",
    "recording.started",
    "recording.stopped",
    "recording.failed",
    "recording.start_failed",
    "recording.stalled",
    "recording.output.opened",
    "recording.output.closed",
}
WINDOW = 300


def _load_token(state):
    path = state / "webhook-token"
    if not path.exists():
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            f.write(secrets.token_urlsafe(32))
    token = path.read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise ValueError("Webhook token 文件格式错误")
    return token


def register(app, engine, port, host="127.0.0.1"):
    authority = f"[{host}]" if ":" in host else host
    token = _load_token(engine.state)
    lock = threading.Lock()
    seen = OrderedDict()
    status = dict(version=3, lastEvent="", lastAt=0, received=0, duplicates=0)

    @app.get("/api/webhook")
    def webhook_status():
        with lock:
            return dict(status, url=f"http://{authority}:{port}/hooks/brec/{token}")

    @app.post("/hooks/brec/<key>")
    def brec_hook(key):
        if not secrets.compare_digest(key.encode(), token.encode()):
            abort(404)
        headers = request.headers
        event_id = headers.get("X-BililiveRecorder-Id", "")
        event = headers.get("X-BililiveRecorder-Event", "")
        stamp = headers.get("X-BililiveRecorder-Timestamp", "")
        now = time.time()
        if (
            headers.get("X-BililiveRecorder-Version") != "3"
            or event not in EVENTS
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", event_id)
            or not re.fullmatch(r"[0-9]{1,12}", stamp)
            or abs(int(now) - int(stamp)) > WINDOW
        ):
            abort(400)
        body = request.get_json()
        if (
            not isinstance(body, dict)
            or body.get("version") != 3
            or body.get("id") != event_id
            or body.get("type") != event
            or not isinstance(body.get("data"), dict)
        ):
            abort(400)
        with lock:
            # Bound memory even under an event storm. Queue dedupe is still handled in SQLite.
            while seen and next(iter(seen.values())) < now - 2 * WINDOW:
                seen.popitem(last=False)
            if event_id in seen:
                status["duplicates"] += 1
            else:
                seen[event_id] = now
                if len(seen) > 4096:
                    seen.popitem(last=False)
                status.update(lastEvent=event, lastAt=now, received=status["received"] + 1)
                engine.wake.set()
        return "", 204
