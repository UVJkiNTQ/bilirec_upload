import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bilirec_upload.engine import Engine
from bilirec_upload.web import create_app


def login(path, uid, token_uid=None):
    cookies = {"DedeUserID": uid, "SESSDATA": "private-value", "bili_jct": "csrf"}
    path.write_text(
        json.dumps(
            {
                "token_info": {"mid": token_uid or uid},
                "cookie_info": {"cookies": [dict(name=k, value=v) for k, v in cookies.items()]},
            }
        )
    )


class TestAccounts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.primary = root / "main.json"
        login(self.primary, "101")
        self.engine = Engine(root, root / "state", "http://127.0.0.1:2356", self.primary, "biliup")
        self.addCleanup(self.engine.db.close)
        self.a = self.engine.accounts
        self.client = create_app(self.engine, 2366).test_client()
        self.url = "http://localhost:18080"
        self.headers = {"X-Biiliupload": "1"}

    def test_account_status_and_separation(self):
        login(self.a.folder / "102.json", "102")
        with patch.object(self.a, "verify", return_value="test") as check:
            self.assertEqual(self.a.require("102"), self.a.folder / "102.json")
            check.assert_called_once_with(self.a.folder / "102.json", "102")
        rows = self.client.get("/api/accounts", base_url=self.url)
        self.assertNotIn(b"private-value", rows.data)
        self.assertNotIn(str(self.primary).encode(), rows.data)
        self.assertEqual({r["uid"] for r in rows.json["rows"]}, {"101", "102"})
        login(self.a.folder / "102.json", "101")
        with self.assertRaises(ValueError):
            self.a.path("102")
        with self.assertRaises(ValueError):
            self.a.path("../main")

    def test_expired_or_wrong_identity(self):
        with (
            patch("bilirec_upload.accounts.subprocess.run", return_value=Mock(returncode=0)),
            patch("bilirec_upload.bili.Creator") as c,
        ):
            c.return_value.s.get.return_value.json.return_value = {
                "data": {"isLogin": True, "mid": 202}
            }
            self.assertFalse(self.a.check("101")["ok"])
            c.return_value.api.assert_not_called()
        login(self.primary, "101", "102")
        self.assertEqual(self.a.list(), [])

    def test_login_uses_isolated_profile(self):
        def spawn(cmd, args, **opts):
            login(Path(opts["cwd"]) / "cookies.json", "202")
            child = Mock(exitstatus=0)
            child.expect.return_value = 0
            return child

        initial = self.primary.read_bytes()
        with (
            patch("bilirec_upload.accounts.pexpect.spawn", side_effect=spawn),
            patch.object(self.a, "verify", return_value="new"),
            patch("bilirec_upload.accounts.threading.Thread"),
        ):
            sid = self.a.start()
            with self.assertRaises(ValueError):
                self.a.start()
            self.a._login(self.a.login)
        resp = self.client.post(
            "/api/login/status", base_url=self.url, json={"id": sid}, headers=self.headers
        )
        self.assertEqual(resp.json["status"], "done")
        self.assertEqual(self.primary.read_bytes(), initial)
        self.assertEqual(self.a.path("202").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.engine.settings(), {})

    def test_login_csrf_cancel_and_no_cache(self):
        self.assertEqual(
            self.client.post("/api/login", base_url=self.url, json={}).status_code, 403
        )
        with patch("bilirec_upload.accounts.threading.Thread"):
            sid = self.a.start()
        self.a.login["png"] = b"image"

        def call(action, key):
            return self.client.post(
                "/api/login/" + action, base_url=self.url, json={"id": key}, headers=self.headers
            )

        self.assertEqual(call("image", "other").status_code, 404)
        image = call("image", sid)
        self.assertEqual(image.data, b"image")
        self.assertEqual(image.headers["Cache-Control"], "no-store")
        self.assertEqual(call("cancel", sid).json["status"], "cancelled")
        self.assertEqual(call("image", sid).status_code, 404)
