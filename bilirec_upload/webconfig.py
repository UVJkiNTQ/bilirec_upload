"""Listener configuration and optional browser HTTP Basic authentication."""

import os
import re
import socket
import stat
import tomllib
from dataclasses import dataclass, field
from ipaddress import ip_address
from pathlib import Path
from secrets import compare_digest

from flask import Response, abort, request


def add_arguments(parser):
    parser.add_argument(
        "--web-config", type=Path, help="Web 配置，默认 ~/.config/biiliupload/web.toml"
    )
    parser.add_argument("--host", help="监听 IP 或本机主机名，默认 127.0.0.1")
    parser.add_argument("--port", type=int, help="Web 端口，默认 2366")
    parser.add_argument("--web-user", help="HTTP Basic 用户名，默认 admin")
    parser.add_argument(
        "--web-password-file", type=Path, help="启用 Web 验证，读取私有单行密码文件"
    )


def load(args):
    path = args.web_config or Path.home() / ".config/biiliupload/web.toml"
    config = {}
    if args.web_config or path.exists():
        with path.open("rb") as f:
            config = tomllib.load(f)
    if config.keys() - {"host", "port", "username", "password_file"}:
        raise ValueError("未知 Web 配置项，请检查 host、port、username、password_file")
    host = args.host if args.host is not None else config.get("host", "127.0.0.1")
    port = args.port if args.port is not None else config.get("port", 2366)
    user = args.web_user if args.web_user is not None else config.get("username")
    password_file = args.web_password_file
    if password_file is None and "password_file" in config:
        value = config["password_file"]
        if not isinstance(value, str) or not value:
            raise ValueError("password_file 需要指定文件路径")
        password_file = path.parent / Path(value).expanduser()

    password = None
    if password_file is not None:
        with password_file.open("rb") as f:
            permissions = os.fstat(f.fileno()).st_mode
            if not stat.S_ISREG(permissions) or permissions & 0o077:
                raise ValueError("密码文件应为私有普通文件，请使用 chmod 600")
            raw = f.read(4097)
        password = raw.removesuffix(b"\n").removesuffix(b"\r")
        if (
            len(raw) > 4096
            or not password.strip()
            or any(c in password for c in (b"\n", b"\r", b"\0"))
        ):
            raise ValueError("密码文件只允许一行非空密码，最多 4096 字节")
        try:
            password.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("请使用 UTF-8 密码文件") from None
    elif user is not None:
        raise ValueError("指定用户名时必须设置密码文件")
    return WebConfig(host, port, "admin" if user is None else user, password)


@dataclass
class WebConfig:
    host: str = "127.0.0.1"
    port: int = 2366
    username: str = "admin"
    password: bytes | None = field(default=None, repr=False)

    def __post_init__(self):
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("Web 端口应为 1–65535")
        if not isinstance(self.username, str) or not re.fullmatch(
            r"[^:\x00-\x1f\x7f]+", self.username
        ):
            raise ValueError("Web 用户名不能为空或包含冒号、控制字符")
        if not isinstance(self.host, str) or not re.fullmatch(r"[a-zA-Z0-9._:-]+", self.host):
            raise ValueError("请指定本机 IP 或主机名")
        # Resolve once. Validate and bind the same concrete IP.
        if self.host.lower() == "localhost":
            self.host = "127.0.0.1"
        try:
            self.ip = ip_address(self.host)
        except ValueError:
            self.ip = ip_address(socket.gethostbyname(self.host))
        if not self.ip.is_loopback and not self.password:
            raise ValueError("监听非回环地址必须启用 Web 密码验证")
        self.callback_host = str(self.ip)
        if self.ip.is_unspecified:
            self.callback_host = "::1" if self.ip.version == 6 else "127.0.0.1"

    def valid_host(self, authority):
        # Preserve forwarded localhost ports, but never accept arbitrary Host names.
        match = re.fullmatch(r"(\[[0-9a-fA-F:]+\]|[a-zA-Z0-9._-]+)(?::([0-9]{1,5}))?", authority)
        if not match or (match[2] and not 1 <= int(match[2]) <= 65535):
            return False
        host = match[1].lower()
        if host in ("localhost", "127.0.0.1", "[::1]", self.host.lower()):
            return True
        try:
            addr = ip_address(host.strip("[]"))
            return self.ip.is_unspecified or addr == self.ip
        except ValueError:
            return False

    def guard(self):
        if not self.valid_host(request.headers.get("Host", "")):
            abort(403)
        if request.endpoint == "brec_hook":
            # Brec uses its own URL token. Do not challenge a machine callback.
            peer = ip_address(request.remote_addr or "0.0.0.0")
            if not peer.is_loopback and str(peer) != self.callback_host:
                abort(403)
            return
        if self.password is not None:
            auth = request.authorization
            if not (
                auth
                and auth.type == "basic"
                and compare_digest((auth.username or "").encode(), self.username.encode())
                and compare_digest((auth.password or "").encode(), self.password)
            ):
                return Response(
                    "请登录录播投稿台",
                    401,
                    headers={"WWW-Authenticate": 'Basic realm="bilirec_upload", charset="UTF-8"'},
                )
        if request.method == "POST":
            if request.headers.get("X-Biiliupload") != "1" or not request.is_json:
                abort(403)
            if request.headers.get(
                "Origin", request.host_url.rstrip("/")
            ) != request.host_url.rstrip("/"):
                abort(403)
