"""Creator center adapter. Keep account credentials and CLI output local."""

import json
import os
import re
import subprocess
from pathlib import Path

import requests


class Creator:
    base = "https://member.bilibili.com"

    def __init__(self, cookie):
        self.s = requests.Session()
        self.s.trust_env = False
        self.s.headers.update({"Referer": self.base + "/", "User-Agent": "Mozilla/5.0"})
        items = json.loads(Path(cookie).read_text())["cookie_info"]["cookies"]
        self.s.cookies.update({i["name"]: i["value"] for i in items})

    def api(self, endpoint, payload=None, **params):
        if payload is not None:
            params["csrf"] = self.s.cookies["bili_jct"]
        r = self.s.request(
            "GET" if payload is None else "POST",
            self.base + endpoint,
            params=params,
            json=payload,
            timeout=15,
            allow_redirects=False,
        )
        data = r.json()
        if data["code"] != 0:
            raise ValueError(f"B站返回 {data['code']}，请检查登录或权限")
        return data.get("data")

    def seasons(self):
        rows = []
        for page in range(1, 51):
            data = self.api("/x2/creative/web/seasons", pn=page, ps=20, draft=1, source=0)
            for item in data["seasons"] or []:
                season = item["season"]
                for section in (item.get("sections") or {}).get("sections") or []:
                    rows.append(
                        dict(
                            season=season["id"],
                            section=section["id"],
                            label=season["title"] + " / " + section["title"],
                        )
                    )
            if page * 20 >= int(data["total"]) or not data["seasons"]:
                break
        return rows

    def episodes(self, job):
        data = self.api("/x2/creative/web/season/section", id=job["section"], sort=0)
        if (data["section"]["seasonId"], data["section"]["id"]) != (job["season"], job["section"]):
            raise ValueError("合集与小节不匹配")
        return data["episodes"] or []

    def existing(self, job):
        if job["section"] and any(e["title"] == job["title"] for e in self.episodes(job)):
            return True
        for page in range(1, 4):
            data = self.api("/x/web/archives", pn=page, ps=30, status="is_pubing,pubed,not_pubed")
            if any(e["Archive"]["title"] == job["title"] for e in data["arc_audits"] or []):
                return True
            if data["page"]["count"] <= page * 30:
                break
        return False

    def finish(self, job):
        data = self.api("/x/vupre/web/archive/view", aid=job["aid"])
        archive = data["archive"]
        if archive["bvid"] != job["bvid"] or archive["title"] != job["title"]:
            raise ValueError("稿件信息不匹配")
        if archive["state"] < 0 and any(
            x in archive["state_desc"] for x in ("退回", "锁定", "不通过", "失败", "删除")
        ):
            return "rejected", archive["state_desc"]
        if job["section"]:

            def included():
                return any(e["aid"] == job["aid"] for e in self.episodes(job))

            if not included():
                if data.get("in_season"):
                    raise ValueError("已在其他合集或等待同步")
                self.api(
                    "/x2/creative/web/season/section/episodes/add",
                    {
                        "sectionId": job["section"],
                        "episodes": [
                            {
                                "aid": job["aid"],
                                "cid": data["videos"][0]["cid"],
                                "title": job["title"],
                            }
                        ],
                    },
                )
                if not included():
                    raise ValueError("等待合集确认")
        return ("done" if archive["state"] == 0 else "review"), archive["state_desc"]


def upload(job, video, cookie, cli, cwd):
    args = [
        cli,
        "-u",
        cookie,
        "upload",
        "--submit",
        "web",
        "--limit",
        "6",
        "--copyright",
        str(job["copyright"]),
        "--tid",
        str(job["tid"]),
        "--title",
        job["title"],
        "--tag",
        job["tags"],
        "--desc",
        job["desc"],
    ]
    if job["source"]:
        args.extend(["--source", job["source"]])
    if job["cover"]:
        args.extend(["--cover", job["cover"]])
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    env["RUST_LOG"] = "info"
    # Never echo biliup output. Error messages may contain access tokens.
    proc = subprocess.run(
        args + [video],
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=86400,
    )
    text = proc.stdout.decode(errors="replace")
    aid = re.search(r'"aid":\s*(?:Number\()?(\d+)', text)
    bv = re.search(r'"bvid":\s*(?:String\()?"(BV[a-zA-Z0-9]+)"', text)
    if proc.returncode or not aid or not bv:
        raise ValueError("未确认投稿结果，需人工核对，已禁止重投")
    return int(aid[1]), bv[1]
