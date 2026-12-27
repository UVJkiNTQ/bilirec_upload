"""Offline regression tests. No user configuration, login or recordings required."""

import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from bilirec_upload import bili, media
from bilirec_upload.engine import Engine
from bilirec_upload.profiles import DEFAULTS, validate
from bilirec_upload.web import create_app


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.t0 = datetime.fromisoformat("2026-08-01T23:58:00+08:00").timestamp()

    def recording(self, rid, name, at, duration=10):
        folder = self.root / f"主播 {rid}"
        folder.mkdir(exist_ok=True)
        video = folder / (name + ".mp4")
        video.write_bytes(b"test")
        start = datetime.fromtimestamp(self.t0 + at, media.TZ)
        video.with_suffix(".xml").write_text(
            f'<i><BililiveRecorderRecordInfo roomid="{rid}" start_time="{start.isoformat()}" '
            f'name="主播 {rid}" title="A &amp; B" /></i>'
        )
        os.utime(video, (start.timestamp(), start.timestamp() + duration))
        return video


class PreviewTests(Workspace):
    def setUp(self):
        super().setUp()
        self.network = self.enterContext(
            patch.object(
                requests.Session,
                "request",
                side_effect=AssertionError("Unexpected network request"),
            )
        )
        self.upload = self.enterContext(patch.object(bili, "upload"))
        self.creator = self.enterContext(patch.object(bili, "Creator"))
        self.enterContext(patch("bilirec_upload.engine.notify"))
        self.enterContext(patch.object(media, "probe", return_value=(10, ("h264", "aac"))))
        self.clock = self.enterContext(
            patch("bilirec_upload.engine.time.time", return_value=self.t0)
        )
        self.rooms = {
            rid: dict(
                roomId=rid,
                id=str(rid),
                uid=rid + 100,
                title="当前标题",
                name=f"主播 {rid}",
                isStreaming=False,
                isRecording=False,
                autoRecord=True,
            )
            for rid in (1, 2, 3)
        }
        self.start()

    def start(self):
        self.engine = Engine(
            self.root,
            self.root / ".state",
            "http://localhost:2356",
            self.root / "missing.json",
            "unavailable",
        )
        self.addCleanup(self.engine.db.close)
        self.engine.http.get = Mock()
        self.engine.http.get.return_value.json.return_value = {"rooms": list(self.rooms.values())}
        self.engine.sync()
        self.client = create_app(self.engine, 2366).test_client()

    def state(self):
        return self.client.get("/api/state", base_url="http://localhost:2366").get_json()

    def post(self, url, **changes):
        return self.client.post(
            "/api/rooms/" + url,
            json=dict(DEFAULTS, **changes),
            base_url="http://localhost:2366",
            headers={"X-Biiliupload": "1"},
        )

    def tick(self, seconds):
        self.clock.return_value = self.t0 + seconds
        self.engine.tick()

    def test_independent_rooms_midnight_wait_restart_and_dedup(self):
        self.recording(1, "old", -120)
        self.assertEqual(
            self.post("1", enabled=True, alias="甲", wait=2, season=9, section=8).status_code, 200
        )
        self.assertEqual(self.post("2", enabled=True, alias="乙", wait=1).status_code, 200)
        self.recording(1, "a", 95)
        self.recording(1, "b", 135)
        self.recording(2, "c", 95)
        self.recording(3, "disabled", 95)
        self.tick(170)
        self.assertEqual([j["room"] for j in self.state()["jobs"]], [2])
        self.tick(270)
        self.engine.db.close()
        self.start()
        self.tick(1000)
        jobs = self.state()["jobs"]
        self.assertEqual(len(jobs), 2)
        self.assertEqual({j["status"] for j in jobs}, {"preview"})
        by_room = {j["room"]: j for j in jobs}
        self.assertEqual(by_room[1]["title"], "【甲直播录像】 2026-08-01 23点场 A & B")
        self.assertEqual([p["path"] for p in by_room[1]["parts"]], ["a.mp4", "b.mp4"])
        self.assertEqual(by_room[1]["section"], 8)
        self.assertEqual(by_room[2]["section"], 0)
        self.assertIn("乙", by_room[2]["title"])
        self.assertFalse(self.state()["publish"])
        self.engine.process({"status": "queued"})
        self.engine.worker()
        self.creator.assert_not_called()
        self.upload.assert_not_called()
        self.network.assert_not_called()

    def test_trial_does_not_save_settings_claim_files_or_enqueue(self):
        self.recording(1, "old", -10000)
        trial = self.post("1/trial", enabled=True, alias="试算")
        self.assertEqual(trial.status_code, 200)
        self.assertIn("试算", trial.get_json()["jobs"][0]["title"])
        self.assertFalse(self.engine.settings())
        self.assertFalse(self.state()["jobs"])
        self.assertIsNone(self.engine.db.execute("SELECT * FROM used").fetchone())
        self.creator.assert_not_called()
        self.upload.assert_not_called()

    def test_recording_blocks_queue_and_captures_cover_once(self):
        self.post("1", enabled=True, wait=1)
        self.recording(1, "active", 5, 100)
        self.rooms[1]["isRecording"] = True
        self.engine.picture = Mock(return_value=b"snapshot")
        for t in (10, 60, 105, 150, 180):
            self.tick(t)
        self.assertEqual(self.state()["jobs"], [])
        self.engine.picture.assert_called_once_with(1, "thumbnail")
        self.rooms[1]["isRecording"] = False
        self.tick(200)
        self.assertEqual(self.state()["jobs"], [])
        self.tick(250)
        (job,) = self.state()["jobs"]
        with self.client.get(job["cover"], base_url="http://localhost:2366") as response:
            self.assertEqual(response.data, b"snapshot")

    def test_config_and_web_guards(self):
        for changes in (
            {"title": "{name.__class__}"},
            {"wait": 0},
            {"section": 123},
            {"enabled": 1},
            {"source": ""},
            {"tags": ","},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.post("1", **changes).status_code, 400)
        self.assertEqual(self.post("99").status_code, 404)
        self.assertEqual(
            self.client.get("/api/state", base_url="http://example.org:2366").status_code, 403
        )
        self.assertEqual(
            self.client.post(
                "/api/rooms/1", json=DEFAULTS, base_url="http://localhost:2366"
            ).status_code,
            403,
        )
        self.assertEqual(validate(dict(DEFAULTS, tags=" 昼，夜 "))["tags"], "昼,夜")
        self.assertFalse(self.engine.settings())

    def test_loopback_forwarding_keeps_origin_checks(self):
        for addr in ("localhost:18080", "127.0.0.1:40521", "[::1]:12456", "localhost"):
            base = "http://" + addr
            with self.subTest(addr=addr):
                with self.client.get("/", base_url=base) as page:
                    self.assertEqual(page.status_code, 200)
                self.assertEqual(self.client.get("/api/state", base_url=base).status_code, 200)
                headers = {"Origin": base, "X-Biiliupload": "1"}
                self.assertEqual(
                    self.client.post(
                        "/api/refresh", base_url=base, json={}, headers=headers
                    ).status_code,
                    200,
                )
                headers["Origin"] = "http://localhost:5555"
                self.assertEqual(
                    self.client.post(
                        "/api/refresh", base_url=base, json={}, headers=headers
                    ).status_code,
                    403,
                )
        for host in (
            "localhost.example.org:18080",
            "localhost:70000",
            "127.0.0.1:0",
            "localhost:abc",
        ):
            self.assertEqual(self.client.get("/", headers={"Host": host}).status_code, 403)

    def test_interrupted_upload_is_not_retried(self):
        self.engine.db.execute(
            "INSERT INTO jobs(room,start,status,info) VALUES(1,0,'sending','{}')"
        )
        self.engine.db.commit()
        self.engine.db.close()
        self.start()
        row = self.engine.db.execute("SELECT * FROM jobs").fetchone()
        self.assertEqual(row["status"], "uncertain")
        self.engine.publish = True
        self.engine.process(row)
        self.upload.assert_not_called()

    def queue_new(self):
        self.engine.publish = True
        (self.root / ".brec-work").mkdir()
        self.engine.accounts.require = Mock(return_value=Path("7.json"))
        self.engine.accounts.path = Mock(return_value=Path("7.json"))
        self.post("1", enabled=True, wait=1, upload=True, account="7")
        self.recording(1, "new", 1)
        self.tick(120)
        self.creator.return_value.existing.return_value = False
        return self.engine.db.execute("SELECT * FROM jobs").fetchone()

    def test_room_upload_off_in_publish_mode(self):
        self.engine.publish = True
        self.post("1", enabled=True, wait=1)
        self.recording(1, "preview", 1)
        self.tick(120)
        self.assertEqual(self.state()["jobs"][0]["status"], "preview")
        self.assertEqual(self.post("1", enabled=True, upload=True).status_code, 400)
        self.upload.assert_not_called()

    def test_changed_account_blocks_old_queue(self):
        row = self.queue_new()
        self.post("1", enabled=True, upload=True, account="8")
        self.engine.process(row)
        self.assertEqual(self.state()["jobs"][0]["status"], "blocked")
        self.upload.assert_not_called()

    def test_disable_upload_blocks_old_queue(self):
        row = self.queue_new()
        self.post("1", enabled=True, upload=False, account="7")
        self.engine.process(row)
        self.assertEqual(self.state()["jobs"][0]["status"], "blocked")
        self.upload.assert_not_called()

    def test_existing_title_stops_before_upload(self):
        row = self.queue_new()
        self.creator.return_value.existing.return_value = True
        self.engine.process(row)
        self.assertEqual(self.state()["jobs"][0]["status"], "blocked")
        self.upload.assert_not_called()

    def test_ambiguous_response_never_reuploads(self):
        row = self.queue_new()
        self.upload.side_effect = subprocess.TimeoutExpired("biliup", 60)
        self.engine.process(row)
        row = self.engine.db.execute("SELECT * FROM jobs").fetchone()
        self.assertEqual(row["status"], "uncertain")
        self.engine.process(row)
        self.upload.assert_called_once()

    def test_post_submission_retry_never_reuploads(self):
        self.queue_new()
        self.upload.return_value = (31, "BVtest")
        creator = self.creator.return_value
        creator.finish.side_effect = [requests.Timeout(), ("done", "开放浏览")]
        for expected in ("submitted", "done"):
            self.engine.process(self.engine.db.execute("SELECT * FROM jobs").fetchone())
            (job,) = self.state()["jobs"]
            self.assertEqual(job["status"], expected)
            self.assertEqual(job["bvid"], "BVtest")
        self.upload.assert_called_once()
        self.network.assert_not_called()


class CreatorTests(unittest.TestCase):
    def test_season_add_verified_and_idempotent(self):
        creator = bili.Creator.__new__(bili.Creator)
        job = dict(aid=7, bvid="BVtest", title="直播录像", season=4, section=8)
        archive = dict(archive=dict(job, state=0, state_desc="开放浏览"), videos=[dict(cid=9)])
        section = dict(section=dict(id=8, seasonId=4), episodes=[])
        included = dict(section, episodes=[{"aid": 7}])
        creator.api = Mock(side_effect=[archive, section, {}, included, archive, included])
        self.assertEqual(creator.finish(job), ("done", "开放浏览"))
        self.assertEqual(creator.finish(job), ("done", "开放浏览"))
        posts = [c.args[1] for c in creator.api.call_args_list if len(c.args) > 1]
        self.assertEqual(
            posts, [{"sectionId": 8, "episodes": [{"aid": 7, "cid": 9, "title": "直播录像"}]}]
        )

    def test_wrong_section_does_not_add(self):
        creator = bili.Creator.__new__(bili.Creator)
        creator.api = Mock(return_value={"section": {"id": 4, "seasonId": 2}})
        with self.assertRaises(ValueError):
            creator.episodes({"section": 4, "season": 1})
        creator.api.assert_called_once()

    @patch("bilirec_upload.bili.subprocess.run")
    def test_parse_cli_output_and_fail_closed_on_unknown_result(self, run):
        job = dict(DEFAULTS, cover="room.jpg")
        run.return_value.returncode = 0
        run.return_value.stdout = b'{"aid": Number(431), "bvid": String("BV1Test")}'
        args = (job, "recording.mp4", "cookie", "biliup", ".")
        self.assertEqual(bili.upload(*args), (431, "BV1Test"))
        self.assertIn("--cover", run.call_args.args[0])
        run.return_value.stdout = b"unknown"
        with self.assertRaises(ValueError):
            bili.upload(*args)


class MediaTests(Workspace):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable")
    def test_opposite_track_order_and_corrupt_fragment(self):
        first = self.recording(1, "first", 1)
        second = self.recording(1, "second", 20)
        bad = self.recording(1, "broken", 30)
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=s=64x64:r=10:d=2",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=48000:cl=mono:d=2",
                "-c:v",
                "mpeg4",
                "-c:a",
                "aac",
                first,
            ],
            check=True,
        )
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                first,
                "-map",
                "0:a",
                "-map",
                "0:v",
                "-c",
                "copy",
                second,
            ],
            check=True,
        )
        parts = sorted(media.scan(self.root, {1: 0}), key=lambda p: p["start"])
        job = media.inspect(parts)
        self.assertFalse(job["blocked"])
        self.assertTrue(parts[-1]["skip"])
        work = self.root / "work"
        work.mkdir()
        result = media.merge(job, work)
        self.assertAlmostEqual(media.probe(result)[0], 4, delta=0.1)
        bad.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            media.merge(job, work)


if __name__ == "__main__":
    unittest.main()
