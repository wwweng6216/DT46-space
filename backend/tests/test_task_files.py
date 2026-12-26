import shutil
import sqlite3
import subprocess
import unittest
from contextlib import closing
from unittest.mock import patch
from uuid import uuid4

import test_server


class TaskFileTests(unittest.TestCase):
    client = test_server.ServerTests.client
    auth = test_server.ServerTests.auth
    login = test_server.ServerTests.login
    captain = test_server.ServerTests.captain
    sync_directory = test_server.ServerTests.sync_directory

    def setUp(self):
        test_server.ServerTests.setUp(self)
        self.api = self.enterContext(self.client())
        self.owner = self.captain(self.api)
        self.sync_directory(self.api, self.owner).raise_for_status()
        self.member = self.auth(self.api, "ou_456")
        self.reader = self.auth(self.api, "ou_other")
        self.task = dict(test_server.ServerTests.task, assignee_id=2)
        self.path = "/api/tasks/1/" + self.task["id"]
        self.entries = self.path + "/entries"
        self.uploads = "/api/tasks/uploads"

    def upload(self, actor, name, content):
        response = self.api.post(self.uploads, headers=actor, files={"file": (name, content)})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def entry(self, actor, kind, version=1, **fields):
        return self.api.post(self.entries, headers=actor, data={
            "request_id": str(uuid4()), "kind": kind, "version": version, **fields,
        })

    def test_archive_preserves_history_and_files_until_permanent_deletion(self):
        file = self.upload(self.owner, "成果.txt", b"archive")
        self.api.post("/api/tasks", headers=self.owner, json=dict(
            self.task, attachment_ids=[file["id"]])).raise_for_status()
        archive = self.path + "/archive"
        page = "/api/tasks/page?scope=team&status="
        download = self.uploads + "/" + file["id"]

        def change(actor, version, archived=True):
            return self.api.patch(archive, headers=actor, json=dict(version=version, archived=archived))

        self.assertEqual(change(self.owner, 1).status_code, 409)
        self.entry(self.member, "submit", text="联调结果").raise_for_status()
        self.entry(self.owner, "approve", 2).raise_for_status()
        self.assertEqual(self.api.delete(self.path + "?version=3", headers=self.owner).status_code, 409)
        self.assertEqual(change(self.reader, 3).status_code, 404)
        self.assertEqual(change(self.member, 3).status_code, 204)
        self.assertEqual(change(self.owner, 3).status_code, 409)
        self.assertEqual(self.api.get("/api/tasks", headers=self.owner).json(), [])
        self.assertEqual(self.api.get("/api/tasks/board?scope=team", headers=self.reader).json()["cards"], [])
        for status in ("all", "done"):
            self.assertEqual(self.api.get(page + status, headers=self.reader).json()["items"], [])
        archived, = self.api.get(page + "archived", headers=self.reader).json()["items"]
        self.assertTrue(archived["archived_at"])
        self.assertTrue(archived["done"])
        self.assertEqual(self.api.get(download, headers=self.reader).content, b"archive")
        self.assertEqual(len(self.api.get(self.entries, headers=self.reader).json()), 2)
        self.assertEqual(self.entry(self.member, "reopen", 4).status_code, 409)
        self.assertEqual(self.entry(self.reader, "comment", 4, text="补充").status_code, 409)
        self.assertEqual(change(self.reader, 4, False).status_code, 404)
        self.assertEqual(self.api.delete(self.path + "?version=4", headers=self.reader).status_code, 404)
        self.assertEqual(change(self.owner, 4, False).status_code, 204)
        self.assertEqual(self.api.get(page + "archived", headers=self.owner).json()["items"], [])
        restored, = self.api.get(page + "done", headers=self.owner).json()["items"]
        self.assertEqual(restored["version"], 5)
        self.assertEqual(self.api.delete(self.path + "?version=4", headers=self.owner).status_code, 409)
        change(self.owner, 5).raise_for_status()
        self.api.delete(self.path + "?version=6", headers=self.owner).raise_for_status()
        self.assertEqual(self.api.get(download, headers=self.owner).status_code, 404)
        self.assertEqual(self.api.get(page + "archived", headers=self.owner).json()["items"], [])

    def test_comment_attachments_ownership_order_retry_and_cascade(self):
        self.api.post("/api/tasks", headers=self.owner, json=self.task).raise_for_status()
        first = self.upload(self.reader, "../文档.txt", b"note")
        self.assertEqual(first["filename"], "文档.txt")
        second = self.upload(self.reader, "photo.png", b"image")
        path = self.uploads + "/" + first["id"]
        self.assertEqual(self.api.get(path).status_code, 401)
        self.assertEqual(self.api.get(path, headers=self.reader).content, b"note")
        self.assertEqual(self.api.get(path, headers=self.member).status_code, 404)
        ids = [second["id"], first["id"]]
        self.assertEqual(self.entry(self.member, "submit", attachment_ids=ids).status_code, 422)
        self.assertEqual(self.entry(self.reader, "comment", attachment_ids=ids * 2).status_code, 422)
        invalid = self.entry(self.reader, "comment", attachment_ids=ids, mention_ids=[999999])
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(self.api.get(path, headers=self.member).status_code, 404)
        self.assertEqual(self.api.get(self.entries, headers=self.owner).json(), [])
        fields = dict(request_id=str(uuid4()), attachment_ids=ids, mention_ids=[1, 2],
                      text='<p><strong>新图</strong><img src="task-upload/' + second["id"] + '"></p>')
        for _ in range(2):
            response = self.api.post(self.entries, headers=self.reader,
                                     data=dict(kind="comment", version=1, **fields),
                                     files={"file": ("legacy.txt", b"legacy")})
            self.assertEqual(response.status_code, 200, response.text)
        fields["attachment_ids"] = ids[::-1]
        conflict = self.api.post(self.entries, headers=self.reader, data=dict(kind="comment", version=1, **fields),
                                 files={"file": ("legacy.txt", b"legacy")})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(self.entry(self.reader, "comment", attachment_ids=ids).status_code, 422)
        entry, = self.api.get(self.entries, headers=self.member).json()
        self.assertEqual(entry["text"], fields["text"])
        self.assertEqual(entry["attachments"], [second, first])
        self.assertEqual(entry["filename"], "legacy.txt")
        legacy = self.entries + "/" + entry["id"] + "/file"
        self.assertEqual(self.api.get(legacy, headers=self.member).content, b"legacy")
        self.assertEqual(self.api.get(path, headers=self.member).content, b"note")
        self.api.delete(self.path + "?version=1", headers=self.owner).raise_for_status()
        self.assertEqual(self.api.get(path, headers=self.reader).status_code, 404)

    def test_only_author_can_edit_and_delete_a_comment(self):
        self.api.post("/api/tasks", headers=self.owner, json=self.task).raise_for_status()
        old = self.upload(self.reader, "old.txt", b"old")
        self.entry(self.reader, "comment", text="初稿", attachment_ids=[old["id"]], mention_ids=[2]).raise_for_status()
        entry, = self.api.get(self.entries, headers=self.reader).json()
        self.assertTrue(entry["mine"])
        self.assertFalse(self.api.get(self.entries, headers=self.owner).json()[0]["mine"])
        url = self.entries + "/" + entry["id"]
        new = self.upload(self.reader, "new.txt", b"new")
        edit = dict(revision=1, text="修改后", attachment_ids=[new["id"]])
        for actor in (self.owner, self.member):
            self.assertEqual(self.api.put(url, headers=actor, json=edit).status_code, 403)
            self.assertEqual(self.api.delete(url + "?revision=1", headers=actor).status_code, 403)
        empty = dict(edit, text=" ", attachment_ids=[])
        self.assertEqual(self.api.put(url, headers=self.reader, json=empty).status_code, 422)
        self.assertEqual(self.api.put(url, headers=self.reader, json=edit).status_code, 204)
        self.assertEqual(self.api.put(url, headers=self.reader, json=edit).status_code, 409)
        self.assertEqual(self.api.delete(url + "?revision=1", headers=self.reader).status_code, 409)
        edited, = self.api.get(self.entries, headers=self.member).json()
        self.assertEqual((edited["revision"], edited["text"], edited["attachments"]), (2, "修改后", [new]))
        self.assertEqual(self.api.get(self.uploads + "/" + old["id"], headers=self.reader).status_code, 404)
        self.assertEqual(self.api.get(self.uploads + "/" + new["id"], headers=self.owner).content, b"new")
        self.assertEqual(self.api.delete(url + "?revision=2", headers=self.reader).status_code, 204)
        self.assertEqual(self.api.get(self.entries, headers=self.reader).json(), [])
        self.assertEqual(self.api.get(self.uploads + "/" + new["id"], headers=self.owner).status_code, 404)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertFalse(db.execute("SELECT 1 FROM activity_logs WHERE action='评论了任务'").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM task_event_notices WHERE entry_id IS NOT NULL").fetchone())
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        self.entry(self.member, "start").raise_for_status()
        start, = self.api.get(self.entries, headers=self.member).json()
        action = self.entries + "/" + start["id"]
        self.assertEqual(self.api.put(action, headers=self.member, json=edit).status_code, 403)
        self.assertEqual(self.api.delete(action + "?revision=1", headers=self.member).status_code, 403)

    def test_replace_description_files_and_expire_drafts(self):
        old = self.upload(self.owner, "old.txt", b"old")
        self.api.post("/api/tasks", headers=self.owner, json={
            **self.task, "attachment_ids": [old["id"]],
        }).raise_for_status()
        draft = self.upload(self.owner, "expired.txt", b"draft")
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE task_files SET created_at = 0")
            db.commit()
        self.assertEqual(self.api.get(self.uploads + "/" + draft["id"], headers=self.owner).status_code, 404)
        new = self.upload(self.owner, "new.txt", b"new")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM task_files").fetchone(), (2,))
        edit = dict(self.task, version=1, done=False, attachment_ids=[new["id"], draft["id"]])
        edit.pop("id")
        self.assertEqual(self.api.put(self.path, headers=self.owner, json=edit).status_code, 422)
        self.assertEqual(self.api.get(self.uploads + "/" + old["id"], headers=self.member).content, b"old")
        edit["attachment_ids"].pop()
        response = self.api.put(self.path, headers=self.owner, json=edit)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["attachments"], [new])
        self.assertEqual(self.api.get(self.uploads + "/" + old["id"], headers=self.owner).status_code, 404)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE users SET tenant_key='other' WHERE id=1")
            db.commit()
        self.assertEqual(self.api.get(self.uploads + "/" + new["id"], headers=self.member).status_code, 404)
        self.assertEqual(self.api.get(self.entries, headers=self.member).status_code, 404)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable")
    def test_hevc_preview_preserves_original(self):
        source = self.db.parent / "source.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=160x90:duration=1",
                        "-c:v", "libx265", "-x265-params", "pools=1:log-level=error", "-tag:v", "hvc1",
                        str(source)], check=True)
        original = source.read_bytes()
        video = self.upload(self.owner, "联调.mp4", original)
        path = self.uploads + "/" + video["id"]
        access = path + "/access?play=true"
        self.assertEqual(self.api.get(access, headers=self.owner).status_code, 202)
        self.assertEqual(self.api.get(access, headers=self.owner).status_code, 204)
        preview = self.api.get(path + "/media?play=true", headers={"Range": "bytes=0-2047"})
        self.assertEqual(preview.status_code, 206)
        self.assertIn(b"avcC", preview.content)
        self.assertEqual(self.api.get(path + "/media").content, original)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg unavailable")
    def test_mov_submission_and_compatible_playback(self):
        source = self.db.parent / "source.MOV"
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=160x90:duration=1",
            "-f", "lavfi", "-i", "anullsrc=duration=1", "-c:v", "libx264", "-c:a", "pcm_s16le",
            str(source),
        ], check=True)
        self.api.post("/api/tasks", headers=self.owner, json=self.task).raise_for_status()
        original = source.read_bytes()
        video = self.upload(self.member, "测试.MOV", original)
        result = self.entry(self.member, "submit", attachment_ids=[video["id"]])
        self.assertEqual(result.json()["stage"], "review")
        path = self.uploads + "/" + video["id"]
        access = path + "/access?play=true"
        self.assertEqual(self.api.get(access, headers=self.owner).status_code, 202)
        self.assertEqual(self.api.get(access, headers=self.owner).status_code, 204)
        preview = self.api.get(path + "/media?play=true")
        self.assertEqual(preview.headers["content-type"], "video/mp4")
        self.assertIn(b"avcC", preview.content)
        self.assertIn(b"mp4a", preview.content)
        self.assertEqual(self.api.get(path + "/media").content, original)

    def test_video_range_and_legacy_download(self):
        data = b"v" * (9 * 1024 * 1024)
        video = self.upload(self.owner, "联调.mp4", data)
        path = self.uploads + "/" + video["id"]
        self.assertEqual(self.api.get(path + "/media").status_code, 401)
        self.assertEqual(self.api.get(path + "/access", headers=self.reader).status_code, 404)
        self.api.get(path + "/access", headers=self.owner).raise_for_status()
        part = self.api.get(path + "/media?play=true", headers={"Range": "bytes=5-14"})
        self.assertEqual(part.status_code, 206)
        self.assertEqual(part.headers["content-type"], "video/mp4")
        self.assertEqual(part.content, data[5:15])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT length(content) FROM task_files").fetchone(), (0,))
            db.execute("UPDATE task_files SET content = ?", (b"legacy",))
            db.commit()
        self.assertEqual(self.api.get(path, headers=self.owner).content, b"legacy")

    def test_only_last_subtask_sends_to_review_and_return_stays_open(self):
        subtasks = [dict(id=str(uuid4()), title=title, assignee_id=1) for title in ("设计", "制作", "装配")]
        self.api.post("/api/tasks", headers=self.owner, json={
            **self.task, "executor_ids": [1], "subtasks": subtasks,
        }).raise_for_status()
        for version, sub in enumerate(subtasks, 1):
            path = self.path + "/subtasks/" + sub["id"]
            response = self.api.patch(path, headers=self.owner, json={"version": version, "done": True})
            self.assertEqual(response.json()["stage"], "review" if version == 3 else "doing")
        returned = self.entry(self.owner, "return", 4, text="请修改")
        self.assertEqual(returned.json()["stage"], "doing")
        submitted = self.entry(self.member, "submit", 5, text="已修改")
        self.assertEqual(submitted.json()["stage"], "review")

    def test_file_size_and_submission_after_subtasks(self):
        oversized = ("big", bytes(8 * 1024 * 1024 + 1))
        with patch("app.modules.task_files.MAX_FILE", 8 * 1024 * 1024):
            self.assertEqual(self.api.post(self.uploads, headers=self.owner, files={"file": oversized}).status_code, 413)
        subtask = dict(id=str(uuid4()), title="校对", assignee_id=1)
        self.api.post("/api/tasks", headers=self.owner, json={
            **self.task, "executor_ids": [1], "subtasks": [subtask],
        }).raise_for_status()
        self.assertEqual(self.entry(self.owner, "submit", text="验收").status_code, 403)
        self.assertEqual(self.entry(self.member, "submit", text="验收").status_code, 409)
        self.entry(self.owner, "start").raise_for_status()
        completed = self.api.patch(self.path + "/subtasks/" + subtask["id"], headers=self.owner,
                                   json={"version": 2, "done": True})
        self.assertEqual(completed.json()["stage"], "review")
        cards = self.api.get("/api/tasks/board?scope=review", headers=self.owner).json()["cards"]
        self.assertEqual([card["id"] for card in cards], [self.task["id"]])
        self.assertEqual(self.entry(self.owner, "submit", 3, text="补交").status_code, 403)
        result = self.upload(self.member, "结果.txt", b"done")
        response = self.entry(self.member, "submit", 3, attachment_ids=[result["id"]])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["stage"], "review")
        self.assertEqual(self.entry(self.reader, "approve", 4).status_code, 403)
        self.assertTrue(self.entry(self.owner, "approve", 4).json()["done"])
