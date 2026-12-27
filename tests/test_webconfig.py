import argparse
import tempfile
import time
from pathlib import Path
from unittest import TestCase
from urllib.parse import urlsplit

from bilirec_upload.engine import Engine
from bilirec_upload.web import create_app
from bilirec_upload.webconfig import WebConfig, add_arguments, load


class WebConfigTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = Engine(self.root, self.root / "state", "", self.root / "missing", "biliup")
        self.addCleanup(self.engine.db.close)
        self.parser = argparse.ArgumentParser()
        add_arguments(self.parser)
        self.config = self.root / "web.toml"
        self.config.write_text(
            'host="127.0.0.2"\nport=8088\nusername="alice"\npassword_file="pw"\n'
        )
        self.pw = self.root / "pw"
        self.pw.write_text("demo-only\n")
        self.pw.chmod(0o600)

    def settings(self, *extra):
        return load(self.parser.parse_args(["--web-config", str(self.config), *extra]))

    def test_cli_overrides_toml(self):
        config = self.settings("--host", "localhost", "--port", "8181", "--web-user", "admin")
        self.assertEqual(
            (str(config.ip), config.port, config.username), ("127.0.0.1", 8181, "admin")
        )
        self.assertNotIn("demo-only", repr(config))
        self.assertEqual(self.settings().password, b"demo-only")

    def test_refuse_unsafe_config(self):
        for opts in (
            dict(host="0.0.0.0"),
            dict(host="::"),
            dict(host="192.0.2.15"),
            dict(port=0),
            dict(port=65536),
        ):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                WebConfig(**opts)
        self.pw.chmod(0o644)
        with self.assertRaises(ValueError):
            self.settings()
        self.pw.chmod(0o600)
        for password in ("", " \n", "a\nb"):
            self.pw.write_text(password)
            with self.assertRaises(ValueError):
                self.settings()

    def test_auth_protects_every_ui_route_and_preserves_post_guard(self):
        web = self.settings()
        client = create_app(self.engine, web=web).test_client()
        url = "http://127.0.0.2:8088"
        for route in (
            "/",
            "/static/ui.js",
            "/api/state",
            "/accounts",
            "/api/accounts",
            "/api/webhook",
        ):
            with self.subTest(route=route):
                response = client.get(route, base_url=url)
                self.assertEqual(response.status_code, 401)
                self.assertIn("Basic", response.headers["WWW-Authenticate"])
                with client.get(route, base_url=url, auth=("alice", "demo-only")) as authorized:
                    self.assertEqual(authorized.status_code, 200)
        self.assertEqual(client.get("/", auth=("alice", "wrong")).status_code, 401)
        self.assertEqual(client.post("/api/login", json={}).status_code, 401)
        opts = dict(base_url=url, auth=("alice", "demo-only"), json={})
        headers = {"X-Biiliupload": "1", "Origin": url}
        self.assertEqual(client.post("/api/refresh", headers=headers, **opts).status_code, 200)
        headers["Origin"] = "http://localhost:9999"
        self.assertEqual(client.post("/api/refresh", headers=headers, **opts).status_code, 403)

    def test_webhook_is_separate_and_uses_listener(self):
        for host, target in (("0.0.0.0", "127.0.0.1"), ("::", "::1"), ("192.0.2.15", "192.0.2.15")):
            web = WebConfig(host, 8088, password=b"test")
            client = create_app(self.engine, web=web).test_client()
            url = urlsplit(client.get("/api/webhook", auth=("admin", "test")).json["url"])
            self.assertEqual((url.hostname, url.port), (target, 8088))
            data = dict(version=3, id="test", type="webhook.test", data={})
            headers = {
                "X-BililiveRecorder-" + key: str(value)
                for key, value in dict(
                    Version=3, Id="test", Event="webhook.test", Timestamp=int(time.time())
                ).items()
            }
            for peer, expected in ((target, 204), ("192.0.2.27", 403)):
                result = client.post(
                    url.path, json=data, headers=headers, environ_overrides={"REMOTE_ADDR": peer}
                )
                self.assertEqual(result.status_code, expected)
