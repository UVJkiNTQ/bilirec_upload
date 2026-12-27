"""Read Brec sidecars without parsing live chat or loading the full XML."""

import functools
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")


@functools.lru_cache(8192)
def metadata(xml, stamp):
    with xml.open("rb") as f:
        match = re.search(rb"<BililiveRecorderRecordInfo\b[^>]+/?>", f.read(16384))
    if not match:
        return None
    tag = match.group()
    if b"<!DOCTYPE" in tag:
        return None
    attrs = ElementTree.fromstring(tag).attrib
    return (
        int(attrs["roomid"]),
        datetime.fromisoformat(attrs["start_time"]).timestamp(),
        attrs["title"],
        attrs["name"],
    )


def scan(root, since):
    for folder in root.iterdir():
        if (
            folder.name.startswith(".")
            or folder.is_symlink()
            or not folder.is_dir()
            or folder.resolve() == Path(__file__).resolve().parents[1]
        ):
            continue
        for video in folder.glob("*.mp4"):
            xml = video.with_suffix(".xml")
            if video.is_symlink() or xml.is_symlink() or not xml.is_file():
                continue
            try:
                stat = video.stat()
                if stat.st_mtime < min(since.values()):
                    continue
                info = metadata(xml, xml.stat().st_mtime_ns)
                if not info:
                    continue
                rid, start, title, name = info
                if rid in since and start >= since[rid]:
                    yield dict(
                        path=str(video),
                        size=stat.st_size,
                        end=stat.st_mtime,
                        start=start,
                        title=title,
                        name=name,
                        room=rid,
                    )
            except (FileNotFoundError, KeyError, ValueError, ElementTree.ParseError):
                continue


def groups(parts, gap):
    batch = []
    end = 0
    for part in sorted(parts, key=lambda f: (f["start"], f["path"])):
        if batch and part["start"] > end + gap:
            yield batch
            batch = []
        batch.append(part)
        end = max(end, part["end"], part["start"])
    if batch:
        yield batch


def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", path],
        capture_output=True,
        timeout=45,
        check=True,
    )
    streams = json.loads(result.stdout)["streams"]
    v, a = ([s for s in streams if s["codec_type"] == k] for k in ("video", "audio"))
    if len(v) != 1 or len(a) != 1:
        raise ValueError("缺少单独的音轨或视频轨")
    v, a = v[0], a[0]
    duration = float(v["duration"])
    if duration <= 0 or abs(duration - float(a["duration"])) > 2:
        raise ValueError("音视频时长异常")
    # A valid container can still have no decodable video frames.
    frame = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            path,
            "-frames:v",
            "1",
            "-an",
            "-vf",
            "scale=8:8",
            "-f",
            "rawvideo",
            "-",
        ],
        capture_output=True,
        timeout=45,
        check=True,
    )
    if not frame.stdout:
        raise ValueError("无可解码画面")
    return duration, (
        v["codec_name"],
        v["width"],
        v["height"],
        v["time_base"],
        a["codec_name"],
        a["sample_rate"],
        a["channels"],
    )


def inspect(parts):
    formats, seconds, warnings, blocked = set(), 0, [], False
    for part in parts:
        try:
            duration, fmt = probe(part["path"])
        except (ValueError, KeyError, subprocess.SubprocessError) as e:
            part["skip"] = str(e) if isinstance(e, ValueError) else "媒体探测失败"
            warnings.append(Path(part["path"]).name + " · " + part["skip"])
            blocked |= part["size"] > 2 * 1024**2
        else:
            part["duration"] = duration
            seconds += duration
            formats.add(fmt)
    if len(formats) != 1 or seconds < 1:
        warnings.append("无可用分段或分段编码参数不一致")
        blocked = True
    return dict(parts=parts, duration=round(seconds, 2), warnings=warnings, blocked=blocked)


def unchanged(parts):
    for p in parts:
        f = Path(p["path"])
        if f.is_symlink() or not f.is_file():
            return False
        s = f.stat()
        if (s.st_size, s.st_mtime) != (p["size"], p["end"]):
            return False
    return True


def merge(job, work):
    parts = [p for p in job["parts"] if not p.get("skip")]
    if job["blocked"] or not parts or not unchanged(job["parts"]):
        raise ValueError("录像已变化或需要人工检查")
    if len(parts) == 1:
        return Path(parts[0]["path"])

    def remux(args, target, strict=True):
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                *(["-xerror"] if strict else []),
                *args,
                "-map",
                "0:v:0",
                "-map",
                "0:a:0",
                "-c",
                "copy",
                target,
            ],
            check=True,
            timeout=14400,
        )

    manifest = work / "files.txt"
    with manifest.open("w") as listing:
        for i, p in enumerate(parts):
            # Brec can swap AAC/H264 track order across reconnects.
            path = work / f"{i}.mp4"
            remux(["-i", p["path"]], path)
            if abs(probe(path)[0] - p["duration"]) > 1:
                raise ValueError("分段封装后时长异常")
            listing.write(f"file '{path.name}'\n")
    result = work / "recording.mp4"
    # FFmpeg corrects short overlaps caused by AAC encoder priming at joins.
    remux(["-f", "concat", "-safe", "1", "-i", manifest], result, strict=False)
    if abs(probe(result)[0] - job["duration"]) > 2:
        raise ValueError("合并后时长异常")
    return result
