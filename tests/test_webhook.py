import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

from flask import Flask

from bilirec_upload.webhook import EVENTS, register


class WebhookTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = SimpleNamespace(state=Path(tmp.name), wake=Mock())
        self.start()
        self.payload = {
            "id": "example-event-001",
            "type": "webhook.test",
            "version": 3,
            "data": {"endpoint": "test", "message": "test"},
        }
        self.headers = {
            "X-BililiveRecorder-Id": self.payload["id"],
            "X-BililiveRecorder-Event": self.payload["type"],
            "X-BililiveRecorder-Timestamp": str(int(time.time())),
            "X-BililiveRecorder-Version": "3",
        }

    def start(self):
        app = Flask(__name__)
        register(app, self.engine, 2366)
        self.client = app.test_client()
        self.path = urlsplit(self.status()["url"]).path

    def status(self):
        return self.client.get("/api/webhook").json

    def test_callback_uses_service_port(self):
        result = self.client.get("/api/webhook", base_url="http://localhost:18080").json
        self.assertEqual(urlsplit(result["url"]).netloc, "127.0.0.1:2366")

    def test_token_survives_restart(self):
        path = self.path
        self.start()
        self.assertEqual(path, self.path)
        self.assertEqual((self.engine.state / "webhook-token").stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            self.client.post(path + "x", headers=self.headers, json=self.payload).status_code, 404
        )
        self.engine.wake.set.assert_not_called()

    def test_deliver_and_deduplicate(self):
        for _ in range(2):
            self.assertEqual(
                self.client.post(self.path, headers=self.headers, json=self.payload).status_code,
                204,
            )
        self.engine.wake.set.assert_called_once_with()
        result = self.status()
        self.assertEqual(result["lastEvent"], "webhook.test")
        self.assertGreater(result["lastAt"], 0)
        self.assertEqual(result["received"], 1)
        self.assertEqual(result["duplicates"], 1)

    def test_event_types_only_wake_monitor(self):
        for i, event in enumerate(EVENTS):
            payload = dict(self.payload, id=str(i), type=event, data={"path": "/untrusted.mp4"})
            headers = self.headers | {
                "X-BililiveRecorder-Id": str(i),
                "X-BililiveRecorder-Event": event,
            }
            self.assertEqual(
                self.client.post(self.path, headers=headers, json=payload).status_code, 204
            )
        self.assertEqual(self.engine.wake.set.call_count, len(EVENTS))

    def test_bad_envelope_or_timestamp(self):
        for key, value in [
            ("Version", "2"),
            ("Event", "stream.started"),
            ("Id", "other"),
            ("Timestamp", "bad"),
            ("Timestamp", str(int(time.time()) + 500)),
            ("Timestamp", str(int(time.time()) - 500)),
        ]:
            headers = self.headers | {"X-BililiveRecorder-" + key: value}
            self.assertEqual(
                self.client.post(self.path, headers=headers, json=self.payload).status_code, 400
            )
        for data in [[], {}, dict(self.payload, version=2), dict(self.payload, data=[])]:
            self.assertEqual(
                self.client.post(self.path, headers=self.headers, json=data).status_code, 400
            )
        self.engine.wake.set.assert_not_called()


if __name__ == "__main__":
    unittest.main()
