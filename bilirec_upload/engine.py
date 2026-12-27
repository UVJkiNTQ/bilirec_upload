"""Monitor Brec, persist recording groups and run the opt-in publishing queue."""

import io
import json
import logging
import sqlite3
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import requests
from PIL import Image

from . import bili, media
from .accounts import Accounts
from .profiles import DEFAULTS, render, validate


def safe_error(exc):
    if isinstance(exc, requests.RequestException):
        return "网络请求失败"
    if type(exc) is ValueError:
        return str(exc)
    return type(exc).__name__


def notify(message):
    logging.warning("%s", message)
    try:
        subprocess.run(["notify-send", "Brec 投稿台", message], timeout=4, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        pass


class Engine:
    def __init__(self, root, state, base, cookie, cli, publish=False):
        self.root, self.state, self.base = root, state, base.rstrip("/")
        self.cookie, self.cli, self.publish = cookie, cli, publish
        self.rooms, self.error, self.synced = {}, "", 0
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.accounts = Accounts(state, cookie, cli)
        self.db = sqlite3.connect(state / "queue.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS config(room INTEGER PRIMARY KEY, settings TEXT, since REAL, modified REAL);
        CREATE TABLE IF NOT EXISTS activity(room INTEGER PRIMARY KEY, last REAL);
        CREATE TABLE IF NOT EXISTS covers(room INTEGER, started REAL, last REAL, path TEXT,
          PRIMARY KEY(room,started));
        CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, room INTEGER, start REAL, status TEXT,
          info TEXT, detail TEXT DEFAULT '', next REAL DEFAULT 0, tries INTEGER DEFAULT 0,
          UNIQUE(room,start));
        CREATE TABLE IF NOT EXISTS used(path TEXT PRIMARY KEY, job INTEGER);
        """)
        with self.db:
            self.db.execute(
                "UPDATE jobs SET status='uncertain',detail='投稿中断，请人工核对' WHERE status='sending'"
            )
        self.http = requests.Session()
        self.http.trust_env = False

    def settings(self):
        with self.lock:
            return {
                row["room"]: (DEFAULTS | json.loads(row["settings"]), row["since"], row["modified"])
                for row in self.db.execute("SELECT * FROM config")
            }

    def save(self, rid, cfg):
        cfg = validate(cfg)
        if cfg["enabled"] and cfg["upload"]:
            cookie = self.accounts.require(cfg["account"])
            if cfg["section"]:
                bili.Creator(cookie).episodes(cfg)
        with self.lock, self.db:
            prev = self.settings().get(rid)
            now = time.time()
            since = prev[1] if prev and prev[0]["enabled"] else now
            if cfg["upload"] and (
                not prev or not prev[0]["upload"] or cfg["account"] != prev[0]["account"]
            ):
                since = now
            self.db.execute(
                "REPLACE INTO config VALUES(?,?,?,?)", (rid, json.dumps(cfg), since, now)
            )
        self.wake.set()

    def sync(self):
        r = self.http.get(self.base + "/api/rooms", timeout=8)
        r.raise_for_status()
        keys = ("id", "roomId", "uid", "name", "title", "isStreaming", "isRecording", "autoRecord")
        self.rooms = {int(x["roomId"]): {k: x[k] for k in keys} for x in r.json()["rooms"]}
        self.synced = time.time()

    def picture(self, rid, kind):
        url = f"{self.base}/api/rooms/{self.rooms[rid]['id']}/{kind}"
        with requests.Session() as client:
            client.trust_env = False
            with client.get(url, timeout=10, stream=True, allow_redirects=False) as r:
                r.raise_for_status()
                raw = r.raw.read(5_000_001)
        if len(raw) > 5_000_000:
            raise ValueError("图片过大")
        with Image.open(io.BytesIO(raw)) as im:
            if im.width * im.height > 12000000:
                raise ValueError("图片尺寸过大")
            target = io.BytesIO()
            im.convert("RGB").save(target, "JPEG", quality=92)
            return target.getvalue()

    def snapshot(self, rid, now, gap):
        with self.lock, self.db:
            prev = self.db.execute(
                "SELECT * FROM covers WHERE room=? ORDER BY started DESC LIMIT 1", (rid,)
            ).fetchone()
            if prev and now - prev["last"] < gap and Path(prev["path"]).is_file():
                self.db.execute(
                    "UPDATE covers SET last=? WHERE room=? AND started=?",
                    (now, rid, prev["started"]),
                )
                return
        dest = self.state / f"{rid}-{int(now)}.jpg"
        dest.write_bytes(self.picture(rid, "thumbnail"))
        with self.lock, self.db:
            self.db.execute("INSERT INTO covers VALUES(?,?,?,?)", (rid, now, now, str(dest)))

    def plan(self, rid, cfg, parts, historical=False):
        job = render(cfg, self.rooms[rid], parts[0])
        job.update(media.inspect(parts))
        job["cover"] = ""
        if cfg["cover"] and not historical:
            with self.lock:
                pic = self.db.execute(
                    "SELECT path FROM covers WHERE room=? AND last>=? AND started<=? "
                    "ORDER BY started LIMIT 1",
                    (rid, parts[0]["start"] - 30, max(p["end"] for p in parts) + 30),
                ).fetchone()
            if pic and Path(pic[0]).is_file():
                job["cover"] = pic[0]
        if cfg["cover"] and not job["cover"]:
            job["warnings"].append("未保存当场封面，使用平台默认封面")
        if len(job["title"]) > 80 or not job["title"].strip():
            job["blocked"] = True
            job["warnings"].append("标题为空或超过 80 字")
        return job

    def tick(self):
        self.sync()
        cfgs = self.settings()
        active = {rid: c for rid, c in cfgs.items() if c[0]["enabled"] and rid in self.rooms}
        if not active:
            return
        now = time.time()
        ready = {}
        with self.lock:
            last_active = dict(self.db.execute("SELECT room,last FROM activity"))
        for rid, (cfg, since, _) in active.items():
            room = self.rooms[rid]
            if room["isStreaming"] is False and room["isRecording"] is False:
                if now - last_active.get(rid, 0) >= cfg["wait"] * 60:
                    ready[rid] = since
                continue
            with self.lock, self.db:
                self.db.execute("REPLACE INTO activity VALUES(?,?)", (rid, now))
            if cfg["cover"] and (room["isRecording"] or room["isStreaming"]):
                try:
                    self.snapshot(rid, now, cfg["wait"] * 60)
                except Exception as exc:
                    logging.warning("房间 %s 封面获取失败 %s", rid, safe_error(exc))
        if not ready:
            return
        with self.lock:
            used = {r[0] for r in self.db.execute("SELECT path FROM used")}
        files = {rid: [] for rid in ready}
        for p in media.scan(self.root, ready):
            if p["path"] not in used:
                files[p["room"]].append(p)
        for rid, parts in files.items():
            cfg, _, revision = active[rid]
            gap = cfg["wait"] * 60
            for batch in media.groups(parts, gap):
                if max(max(p["end"], p["start"]) for p in batch) + gap > now:
                    continue
                job = self.plan(rid, cfg, batch)
                if not media.unchanged(batch):
                    continue
                with self.lock, self.db:
                    if self.settings()[rid][2] != revision:
                        break
                    status = (
                        "blocked"
                        if job["blocked"]
                        else ("queued" if self.publish and cfg["upload"] else "preview")
                    )
                    cur = self.db.execute(
                        "INSERT INTO jobs(room,start,status,info) VALUES(?,?,?,?)",
                        (rid, batch[0]["start"], status, json.dumps(job)),
                    )
                    self.db.executemany(
                        "INSERT INTO used VALUES(?,?)", [(p["path"], cur.lastrowid) for p in batch]
                    )
                logging.info("房间 %s · %s · %s", rid, status, job["title"])
                if job["blocked"]:
                    notify(f"{rid} 录像需要检查")

    def monitor(self):
        while True:
            self.wake.clear()
            try:
                self.tick()
                self.error = ""
            except Exception as exc:
                message = safe_error(exc)
                if self.error != message:
                    logging.error("监控失败 %s", message)
                self.error = message
            self.wake.wait(30)

    def update(self, jid, job, status, detail="", delay=0, tries=0):
        with self.lock, self.db:
            self.db.execute(
                "UPDATE jobs SET info=?,status=?,detail=?,next=?,tries=? WHERE id=?",
                (json.dumps(job), status, detail, time.time() + delay, tries, jid),
            )

    def process(self, row):
        if not self.publish:
            return
        jid, rid, stage = row["id"], row["room"], row["status"]
        job = json.loads(row["info"])
        if stage not in ("queued", "submitted", "review"):
            return
        try:

            def authorized():
                cfg, since, _ = self.settings()[rid]
                return (
                    cfg["enabled"]
                    and cfg["upload"]
                    and job.get("upload")
                    and cfg["account"] == job.get("account")
                    and row["start"] >= since
                    and (cfg["season"], cfg["section"]) == (job["season"], job["section"])
                )

            if not job.get("account"):
                self.update(jid, job, "blocked", "历史任务没有绑定投稿账号")
                return
            if stage == "queued":
                if not authorized():
                    self.update(jid, job, "blocked", "上传开关、账号或合集已变更")
                    return
                with tempfile.TemporaryDirectory(dir=self.root / ".brec-work") as tmp:
                    video = media.merge(job, Path(tmp))
                    cookie = self.accounts.require(job["account"])
                    if bili.Creator(cookie).existing(job):
                        self.update(jid, job, "blocked", "已有同名稿件，请核对")
                        return
                    self.sync()
                    room = self.rooms[rid]
                    if (
                        room["isStreaming"] is not False
                        or room["isRecording"] is not False
                        or not media.unchanged(job["parts"])
                        or not authorized()
                    ):
                        self.update(jid, job, "blocked", "房间或文件状态变化，请核对")
                        return
                    cookie = self.accounts.path(job["account"])
                    self.update(jid, job, "sending")
                    stage = "sending"
                    job["aid"], job["bvid"] = bili.upload(job, video, cookie, self.cli, self.state)
                    self.update(jid, job, "submitted")
                    stage = "submitted"
            status, msg = bili.Creator(self.accounts.path(job["account"])).finish(job)
            self.update(jid, job, status, msg, 600)
            if status == "rejected":
                notify(f"{job['bvid']} {msg}")
        except Exception as exc:
            tries = row["tries"] + 1
            if stage == "sending":
                stage = "uncertain"
            elif tries >= 8:
                stage = "blocked"
            self.update(jid, job, stage, safe_error(exc), min(3600, 60 * 2**tries), tries)
            if tries == 1 or stage in ("blocked", "uncertain"):
                notify(f"{rid} · {stage} · {safe_error(exc)}")

    def worker(self):
        if not self.publish:
            return
        (self.root / ".brec-work").mkdir(mode=0o700, exist_ok=True)
        while True:
            with self.lock:
                row = self.db.execute(
                    "SELECT * FROM jobs WHERE status IN ('queued','submitted','review') "
                    "AND next<=? ORDER BY next,id LIMIT 1",
                    (time.time(),),
                ).fetchone()
            if row:
                self.process(row)
            else:
                time.sleep(10)
