"""Local biliup profiles. Only public identity and health information reach the UI."""

import json
import os
import secrets
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pexpect
from flask import Response, abort, request

from . import bili


def identity(path):
    try:
        data = json.loads(path.read_bytes())
        uid = str(data["token_info"]["mid"])
        cookies = {i["name"]: i["value"] for i in data["cookie_info"]["cookies"]}
        if (
            uid.isascii()
            and uid.isdigit()
            and int(uid) > 0
            and uid == str(cookies["DedeUserID"])
            and cookies["bili_jct"]
            and cookies["SESSDATA"]
        ):
            return uid
    except (KeyError, ValueError, TypeError, OSError):
        pass
    raise ValueError("登录文件缺失或 UID 不匹配，请重新扫码")


def cli_env():
    return {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}


class Accounts:
    def __init__(self, state, primary, cli):
        self.folder = state / "accounts"
        self.folder.mkdir(mode=0o700, exist_ok=True)
        self.primary = primary
        self.cli = cli
        self.lock = threading.RLock()
        self.check_lock = threading.Lock()
        self.results = {}
        self.login = None

    def files(self):
        paths = {}
        try:
            paths[identity(self.primary)] = self.primary
        except ValueError:
            pass
        for path in self.folder.glob("*.json"):
            if path.stem.isdigit() and not path.is_symlink():
                paths[path.stem] = path
        return paths

    def path(self, uid):
        path = self.files().get(uid)
        if not path or identity(path) != uid:
            raise ValueError("找不到绑定的 biliup 账号，已停止投稿")
        return path

    def list(self):
        with self.lock:
            return [
                dict(
                    uid=uid,
                    **self.results.get(uid, dict(name="", ok=False, checked=0, message="待检测")),
                )
                for uid in self.files()
            ]

    def verify(self, path, uid):
        if identity(path) != uid:
            raise ValueError("账号 UID 不一致")
        # Give the CLI a private working directory for its rotating logs.
        with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
            result = subprocess.run(
                [self.cli, "-u", path, "list", "-m", "1"],
                env=cli_env(),
                cwd=tmp,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=35,
            )
        if result.returncode or identity(path) != uid:
            raise ValueError("biliup 检测失败，请检查网络或重新扫码")
        creator = bili.Creator(path)
        resp = creator.s.get(
            "https://api.bilibili.com/x/web-interface/nav", timeout=10, allow_redirects=False
        )
        resp.raise_for_status()
        nav = resp.json().get("data") or {}
        if not nav.get("isLogin") or str(nav.get("mid")) != uid:
            raise ValueError("登录已失效或账号不匹配，请重新扫码")
        creator.api("/x/web/archives", pn=1, ps=1, status="is_pubing,pubed,not_pubed")
        return nav["uname"]

    def check(self, uid):
        with self.check_lock:
            try:
                name = self.verify(self.path(uid), uid)
                info = dict(name=name, ok=True, message="可用")
            except Exception as exc:
                msg = str(exc) if type(exc) is ValueError else "检测失败，请检查网络和 biliup"
                info = dict(name=self.results.get(uid, {}).get("name", ""), ok=False, message=msg)
            info["checked"] = time.time()
            with self.lock:
                self.results[uid] = info
            return info

    def require(self, uid):
        info = self.check(uid)
        if not info["ok"]:
            raise ValueError(info["message"])
        return self.path(uid)

    def monitor(self):
        while True:
            for uid in self.files():
                self.check(uid)
            time.sleep(1800)

    def start(self):
        with self.lock:
            if self.login and self.login["status"] in ("starting", "waiting", "checking"):
                raise ValueError("已有扫码任务，请先完成或取消")
            session = dict(
                id=secrets.token_urlsafe(20),
                status="starting",
                message="正在生成二维码",
                cancel=threading.Event(),
                png=None,
                uid="",
                expires=time.time() + 180,
            )
            self.login = session
            threading.Thread(target=self._login, args=(session,), daemon=True).start()
            return session["id"]

    def _login(self, session):
        def update(status, message, png=None, uid=""):
            with self.lock:
                if not session["cancel"].is_set():
                    session.update(status=status, message=message, png=png, uid=uid)

        try:
            with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
                path = Path(tmp) / "cookies.json"
                qr = Path(tmp) / "qrcode.png"
                child = pexpect.spawn(
                    self.cli,
                    ["-u", "cookies.json", "login"],
                    cwd=tmp,
                    env=cli_env(),
                    encoding="utf-8",
                    codec_errors="replace",
                    timeout=10,
                )
                try:
                    # biliup 1.2.1 selects SMS initially. Never submit a different option.
                    child.expect("扫码登录")
                    child.send("\x1b[B")
                    child.expect("❯ 扫码登录")
                    child.send("\r")
                    while not session["cancel"].is_set() and time.time() < session["expires"]:
                        if child.expect([pexpect.EOF, pexpect.TIMEOUT], timeout=0.4) == 0:
                            break
                        if session["png"] is None and qr.is_file():
                            image = qr.read_bytes()
                            if image.startswith(b"\x89PNG") and b"IEND" in image:
                                update("waiting", "请使用哔哩哔哩 App 扫码并确认登录", image)
                    else:
                        update("expired", "二维码已超时，请重新生成")
                        return
                finally:
                    child.close(force=True)
                if session["cancel"].is_set():
                    return
                if child.exitstatus != 0 or not path.is_file():
                    update("expired", "二维码已失效或登录未完成，请重试")
                    return
                update("checking", "已扫码，正在验证账号")
                uid = identity(path)
                with self.check_lock:
                    name = self.verify(path, uid)
                    with self.lock:
                        if session["cancel"].is_set():
                            return
                        path.chmod(0o600)
                        path.replace(self.folder / (uid + ".json"))
                        self.results[uid] = dict(
                            name=name, ok=True, message="可用", checked=time.time()
                        )
                        update("done", f"已接入 {name}（UID {uid}）", uid=uid)
        except Exception:
            # pexpect errors may contain the QR challenge or CLI credentials.
            update("failed", "扫码登录失败，请检查 biliup 版本、网络并重试")


def register(app, engine):
    accounts = engine.accounts

    @app.get("/accounts")
    def accounts_page():
        return app.send_static_file("accounts.html")

    @app.get("/api/accounts")
    def account_list():
        cfgs = engine.settings()
        rows = accounts.list()
        for row in rows:
            row["rooms"] = [
                rid for rid, (cfg, _, _) in cfgs.items() if cfg["account"] == row["uid"]
            ]
        return {"rows": rows}

    @app.post("/api/accounts/<uid>/check")
    def check(uid):
        if uid not in accounts.files():
            abort(404)
        return accounts.check(uid)

    @app.post("/api/login")
    def start():
        try:
            return dict(id=accounts.start())
        except ValueError as exc:
            return dict(error=str(exc)), 409

    @app.post("/api/login/<action>")
    def login(action):
        with accounts.lock:
            session = accounts.login
            if not session or session["id"] != request.json.get("id"):
                abort(404)
            if action == "cancel":
                if session["status"] in ("starting", "waiting", "checking"):
                    session["cancel"].set()
                    session.update(status="cancelled", png=None, message="已取消")
            elif action == "image" and session["png"]:
                return Response(session["png"], mimetype="image/png")
            elif action != "status":
                abort(404)
            return {key: session[key] for key in ("status", "message", "uid", "expires")}
