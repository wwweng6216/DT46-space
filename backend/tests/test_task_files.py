import sqlite3
import unittest
from contextlib import closing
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

    def test_file_size_and_submission_after_subtasks(self):
        oversized = ("big", bytes(8 * 1024 * 1024 + 1))
        self.assertEqual(self.api.post(self.uploads, headers=self.owner, files={"file": oversized}).status_code, 413)
        subtask = dict(id=str(uuid4()), title="校对", assignee_id=1)
        self.api.post("/api/tasks", headers=self.owner, json={
            **self.task, "executor_ids": [1], "subtasks": [subtask],
        }).raise_for_status()
        self.assertEqual(self.entry(self.owner, "submit", text="验收").status_code, 403)
        self.assertEqual(self.entry(self.member, "submit", text="验收").status_code, 409)
        self.entry(self.owner, "start").raise_for_status()
        self.api.patch(self.path + "/subtasks/" + subtask["id"], headers=self.owner,
                       json={"version": 2, "done": True}).raise_for_status()
        result = self.upload(self.member, "结果.txt", b"done")
        response = self.entry(self.member, "submit", 3, attachment_ids=[result["id"]])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["stage"], "review")
        self.assertEqual(self.entry(self.reader, "approve", 4).status_code, 403)
        self.assertTrue(self.entry(self.owner, "approve", 4).json()["done"])
