"""Validate per-room settings and render a submission from Brec metadata."""

import string
from datetime import datetime

from . import media

DEFAULTS = dict(
    enabled=False,
    upload=False,
    account="",
    alias="",
    title="【{alias}直播录像】 {date} {hour}点场 {title}",
    desc="{name}: https://space.bilibili.com/{uid}\n直播间：https://live.bilibili.com/{room}",
    tags="直播回放,直播录像",
    tid=171,
    copyright=2,
    source="https://live.bilibili.com/{room}",
    season=0,
    section=0,
    label="",
    cover=True,
    wait=10,
)


def validate(cfg):
    if not isinstance(cfg, dict) or cfg.keys() != DEFAULTS.keys():
        raise ValueError("配置字段不完整")
    for k, default in DEFAULTS.items():
        if type(cfg[k]) is not type(default):
            raise ValueError("配置类型不正确")
        if isinstance(default, str):
            cfg[k] = cfg[k].strip()
            if len(cfg[k]) > 2000:
                raise ValueError("配置文本过长")
    if cfg["account"] and not (cfg["account"].isascii() and cfg["account"].isdigit()):
        raise ValueError("账号 UID 无效")
    if cfg["upload"] and not cfg["account"]:
        raise ValueError("上传 B 站需要先选择 biliup 账号")
    if not 1 <= cfg["wait"] <= 1440 or not 1 <= cfg["tid"] <= 99999:
        raise ValueError("等待时间或分区 ID 无效")
    if min(cfg["season"], cfg["section"]) < 0 or bool(cfg["season"]) != bool(cfg["section"]):
        raise ValueError("请同时填写合集和小节")
    if cfg["copyright"] not in (1, 2, 3) or (cfg["copyright"] == 2 and not cfg["source"]):
        raise ValueError("转载须填写来源")
    tags = [t.strip() for t in cfg["tags"].replace("，", ",").split(",") if t.strip()]
    if not 1 <= len(tags) <= 10 or not cfg["title"]:
        raise ValueError("请填写标题及 1–10 个标签")
    cfg["tags"] = ",".join(tags)
    for key in ("title", "desc", "source"):
        for _, name, spec, conv in string.Formatter().parse(cfg[key]):
            if name is not None and (
                name not in {"alias", "name", "room", "uid", "title", "date", "hour", "time"}
                or spec
                or conv
            ):
                raise ValueError("模板变量无效")
    return cfg


def render(cfg, room, part):
    dt = datetime.fromtimestamp(part["start"], media.TZ)
    values = dict(
        name=part["name"],
        alias=cfg["alias"] or part["name"],
        title=part["title"],
        date=dt.strftime("%Y-%m-%d"),
        hour=dt.strftime("%H"),
        time=dt.strftime("%H:%M"),
        room=part["room"],
        uid=room["uid"],
    )
    result = {
        k: cfg[k]
        for k in ("tags", "tid", "copyright", "season", "section", "label", "account", "upload")
    }
    result.update({k: cfg[k].format(**values) for k in ("title", "desc", "source")})
    if cfg["copyright"] != 2:
        result["source"] = ""
    return result
