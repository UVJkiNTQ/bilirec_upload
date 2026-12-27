"""Command-line entry point and service lifecycle."""

import argparse
import fcntl
import logging
import os
import threading
from pathlib import Path

from cheroot.wsgi import Server

from . import webconfig
from .engine import Engine
from .web import create_app


def main(default_root=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--root", type=Path, default=default_root or Path.cwd(), help="Brec 录像根目录"
    )
    parser.add_argument("--state", type=Path, default=Path.home() / ".local/state/biiliupload")
    parser.add_argument("--brec", default="http://127.0.0.1:2356")
    webconfig.add_arguments(parser)
    parser.add_argument(
        "--cookie", type=Path, default=Path.home() / ".config/biiliupload/cookies.json"
    )
    parser.add_argument("--biliup", default="biliup")
    parser.add_argument("--publish", action="store_true", help="开启真实投稿，仅处理新任务")
    args = parser.parse_args()
    try:
        web = webconfig.load(args)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (args.state / "lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    engine = Engine(
        args.root.resolve(),
        args.state.resolve(),
        args.brec,
        args.cookie.resolve(),
        args.biliup,
        args.publish,
    )
    server = Server((str(web.ip), web.port), create_app(engine, web=web), numthreads=8)
    server.prepare()
    for fn in (engine.monitor, engine.worker, engine.accounts.monitor):
        threading.Thread(target=fn, daemon=True).start()
    logging.info(
        "监听 %s 端口 %s · Web 验证%s · %s",
        web.ip,
        web.port,
        "开启" if web.password else "关闭",
        "真实投稿" if args.publish else "试运行",
    )
    try:
        server.serve()
    finally:
        server.stop()


if __name__ == "__main__":
    main()
