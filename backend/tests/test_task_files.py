import os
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

    def library(self, actor, **params):
        response = self.api.get("/api/files", headers=actor, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def change_file(self, actor, item, action="trash"):
        return self.api.post(f"/api/files/{item['id']}/{action}", headers=actor,
                             json={"version": item["version"], "legacy": item["legacy"]})

    def test_expense_files_include_originals_and_follow_claim_versions(self):
        from io import BytesIO
        from PIL import Image

        image = BytesIO()
        Image.new("RGB", (32, 32), "white").save(image, "JPEG")
        pdf = test_server.ServerTests().invoice_pdf()
        jpg = image.getvalue()
        fields = dict(id=str(uuid4()), title="底盘/电机", group="算法组", cents="1200")
        files = {"invoice": ("a.pdf", pdf), "payment": ("b.jpg", jpg), "purchase": ("c.jpg", jpg)}
        claim = self.api.post("/api/expenses", headers=self.member, data=fields, files=files).raise_for_status().json()
        path = "/api/expenses/" + claim["id"]
        self.upload(self.member, "附件.txt", b"abc")
        page = self.library(self.member, view="expenses", order="size")
        self.assertEqual(page["count"], 3)
        self.assertEqual(page["totals"], {"document": len(pdf), "image": 2 * len(jpg)})
        self.assertEqual(page["bytes"], len(pdf) + 2 * len(jpg))
        self.assertEqual(len({item["id"] for item in page["items"]}), 3)
        self.assertEqual(self.library(self.member)["bytes"], page["bytes"] + 3)
        self.assertEqual(self.library(self.member, view="mine")["count"], 4)
        self.assertEqual(self.library(self.member, view="staged")["count"], 1)
        self.assertEqual(self.library(self.member, view="trash")["count"], 0)
        self.assertEqual(self.library(self.member, q="电机 小林 发票")["count"], 1)
        self.assertEqual(self.library(self.member, kind="image")["count"], 2)
        self.assertEqual(self.library(self.member, order="size", limit=1, offset=1)["items"], page["items"][1:2])
        for item in page["items"]:
            self.assertEqual(item["source"], "expense")
            self.assertEqual(item["expense_id"], claim["id"])
            self.assertNotIn("/", item["filename"])
            self.assertTrue(item["reason"])
            self.assertFalse(item["can_purge"])
            original = self.api.get(path + "/" + item["evidence"], headers=self.member, params={"version": item["version"]})
            self.assertEqual(original.content, files[item["evidence"]][1])
            for action in ("trash", "restore", "purge"):
                self.assertEqual(self.change_file(self.member, item, action).status_code, 422)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE expenses SET invoice = payment, version = version + 1")
            db.commit()
        self.assertEqual(self.api.get(path + "/invoice?version=1", headers=self.member).status_code, 409)
        invoice, = self.library(self.member, q="发票")["items"]
        self.assertEqual((invoice["kind"], invoice["size"], invoice["version"]), ("image", len(jpg), "2"))
        self.assertTrue(invoice["filename"].endswith(".jpg"))
        self.api.post(path, headers=self.owner, json={"action": "reject", "reason": "重填", "version": 2}).raise_for_status()
        self.api.delete(path + "?version=3", headers=self.member).raise_for_status()
        self.assertEqual(self.library(self.member, view="expenses")["count"], 0)
        self.assertEqual(self.library(self.owner)["bytes"], 0)

    def test_expense_files_isolate_roles_and_admin_read_does_not_grant_finance(self):
        server = test_server.ServerTests()
        claim = server.expense(self.api, self.owner, title="采购相机").raise_for_status().json()
        path = "/api/expenses/" + claim["id"]
        access = dict(role="captain", managed_groups=[], finance=False, budget=False, cross_assign=False,
                      manage_members=False, access_version=0)
        def change_access(**change):
            access.update(change)
            self.api.put("/api/members/2/access", headers=self.owner, json=access).raise_for_status()
            access["access_version"] += 1

        self.assertEqual(self.library(self.owner)["count"], 1)
        self.assertEqual(self.library(self.member)["bytes"], 0)
        self.assertEqual(self.library(self.member, view="expenses")["items"], [])
        self.assertEqual(self.api.get(path + "/invoice", headers=self.member).status_code, 404)
        change_access()
        self.assertEqual(self.library(self.member, view="expenses")["count"], 1)
        self.assertEqual(self.library(self.member, view="mine")["count"], 0)
        self.assertEqual(self.api.get("/api/expenses", headers=self.member).json()[0]["id"], claim["id"])
        self.assertEqual(self.api.get(path + "/invoice", headers=self.member).content, server.invoice_pdf())
        edit = dict(title="修改", group="算法组", cents="100", version="1")
        self.assertEqual(self.api.put(path, headers=self.member, data=edit).status_code, 404)
        self.assertEqual(self.api.put(path + "/invoice", headers=self.member, json={"number": "1"}).status_code, 404)
        self.assertEqual(self.api.post(path + "/recognize?version=1", headers=self.member).status_code, 404)
        self.assertEqual(self.api.post(path, headers=self.member, json={"action": "approve"}).status_code, 403)
        self.assertEqual(self.api.get("/api/expenses/export", headers=self.member).status_code, 403)
        self.assertEqual(self.api.get("/api/expenses/summary", headers=self.member).status_code, 403)
        change_access(role="member", finance=True)
        self.assertEqual(self.library(self.member, q="采购相机")["count"], 1)
        self.assertEqual(self.api.get(path + "/invoice", headers=self.member).status_code, 200)
        change_access(finance=False, budget=True, manage_members=True)
        self.assertEqual(self.library(self.member, q="采购相机")["count"], 0)
        self.assertEqual(self.library(self.member, view="expenses")["totals"], {})
        self.assertEqual(self.api.get(path + "/invoice", headers=self.member).status_code, 404)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE users SET role='captain' WHERE open_id='ou_other'")
            db.commit()
        self.assertEqual(self.library(self.reader)["count"], 0)
        self.assertEqual(self.api.get(path + "/invoice", headers=self.reader).status_code, 403)

    def test_storage_uses_upload_volume_and_updates_even_when_listing_is_unchanged(self):
        from types import SimpleNamespace

        directory = self.db.with_name(self.db.name + ".files")
        space = SimpleNamespace(total=1000000, free=400000)
        with patch("shutil.disk_usage", side_effect=[FileNotFoundError(), space]) as usage:
            self.assertEqual(self.library(self.owner)["storage"], {"total": 1000000, "free": 400000})
            self.assertEqual([call.args[0] for call in usage.call_args_list], [directory, directory.parent])
        self.upload(self.owner, "样例.txt", b"example")
        with patch("shutil.disk_usage", return_value=space) as usage:
            self.assertEqual(self.library(self.owner)["storage"]["free"], 400000)
            usage.assert_called_once_with(directory)
            space.free = 0
            self.assertEqual(self.library(self.owner)["storage"]["free"], 0)
            self.assertEqual(self.library(self.reader, view="trash")["storage"]["free"], 0)
        with patch("shutil.disk_usage", side_effect=PermissionError()):
            page = self.library(self.owner)
            self.assertIsNone(page["storage"])
            self.assertEqual(page["bytes"], 7)

    def test_index_expires_at_draft_and_trash_deadlines_without_another_write(self):
        from app.modules.task_files import STAGING_TIME, TRASH_TIME

        self.upload(self.owner, "回收.txt", b"old")
        self.change_file(self.owner, self.library(self.owner)["items"][0]).raise_for_status()
        self.upload(self.owner, "草稿.txt", b"draft")
        draft = self.library(self.owner)
        trash = self.library(self.owner, view="trash")
        self.assertEqual((draft["staged_count"], draft["trash_count"]), (1, 1))
        self.assertEqual(self.library(self.reader)["count"], 0)
        self.assertEqual(self.library(self.owner)["count"], 1)
        with patch("app.modules.file_library.time", return_value=draft["items"][0]["created_at"] + STAGING_TIME + 1):
            page = self.library(self.owner)
            self.assertEqual((page["count"], page["staged_count"], page["trash_count"]), (0, 0, 1))
        with patch("app.modules.file_library.time", return_value=trash["items"][0]["removed_at"] + TRASH_TIME):
            self.assertEqual(self.library(self.owner, view="trash")["trash_count"], 0)

    def test_index_refreshes_search_and_permissions_without_changing_the_files(self):
        file = self.upload(self.owner, "数据.xlsx", b"table")
        self.api.post("/api/tasks", headers=self.owner, json=dict(
            self.task, attachment_ids=[file["id"]])).raise_for_status()
        original, = self.library(self.member)["items"]
        self.assertIsNone(original["reason"])
        edit = dict(self.task, title="修改后的标题", assignee_id=1, attachment_ids=[file["id"]],
                    version=1, done=False)
        edit.pop("id")
        self.api.put(self.path, headers=self.owner, json=edit).raise_for_status()
        self.assertEqual(self.library(self.member, q=original["title"])["count"], 0)
        changed, = self.library(self.member, q=edit["title"])["items"]
        self.assertIsNotNone(changed["reason"])
        self.assertNotEqual(changed["version"], original["version"])
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE users SET name='新名字' WHERE id=1")
            db.execute("UPDATE task_assignments SET assignee_id=2")
            db.commit()
        refreshed, = self.library(self.member, q="新名字 XLSX")["items"]
        self.assertIsNone(refreshed["reason"])
        self.assertEqual(refreshed["uploader"], "新名字")

    def test_switching_accounts_only_shares_published_files(self):
        from app.modules.file_library import disk_size

        shared = self.upload(self.owner, "任务.txt", b"shared")
        self.api.post("/api/tasks", headers=self.owner, json=dict(
            self.task, attachment_ids=[shared["id"]])).raise_for_status()
        self.upload(self.owner, "管理员草稿.txt", b"owner")
        self.upload(self.reader, "队员草稿.txt", b"reader")
        self.assertEqual(self.library(self.owner)["bytes"], 11)
        with patch("app.modules.file_library.disk_size", wraps=disk_size) as reads:
            for actor, draft, size in [(self.reader, "队员草稿.txt", 12), (self.owner, "管理员草稿.txt", 11)]:
                page = self.library(actor, order="size")
                self.assertEqual(page["bytes"], size)
                self.assertEqual({x["filename"] for x in page["items"]}, {"任务.txt", draft})
                task = next(x for x in page["items"] if x["title"])
                self.assertEqual(bool(task["reason"]), actor == self.reader)
                self.assertEqual(self.library(actor, view="staged")["count"], 1)
        self.assertEqual(reads.call_count, 7)
        self.assertEqual(self.library(self.member, view="mine")["count"], 0)
        self.assertEqual(self.library(self.member)["bytes"], 6)

    def test_cleanup_checks_age_of_each_orphan_and_ignores_unknown_suffixes(self):
        from app.core.database import create_database
        from app.modules.task_files import clean_files

        directory = self.db.with_name(self.db.name + ".files")
        directory.mkdir(exist_ok=True)
        source = directory / uuid4().hex
        preview = source.with_suffix(".mp4")
        other = directory / uuid4().hex
        unknown = other.with_suffix(".tmp")
        for path in (source, preview, other, unknown):
            path.write_bytes(b"data")
        for path in (preview, unknown):
            os.utime(path, (0, 0))
        engine = create_database(self.settings.DATABASE_URL)
        self.addCleanup(engine.dispose)
        clean_files(engine)
        self.assertFalse(preview.exists())
        for path in (source, other, unknown):
            self.assertEqual(path.read_bytes(), b"data")

    def test_missing_original_cannot_be_removed_or_restored_by_stale_action(self):
        file = self.upload(self.member, "说明.txt", b"original")
        self.api.post("/api/tasks", headers=self.member, json=dict(
            self.task, attachment_ids=[file["id"]])).raise_for_status()
        path = self.db.with_name(self.db.name + ".files") / file["id"].replace("-", "")
        active, = self.library(self.member)["items"]
        url = self.uploads + "/" + file["id"]
        self.api.get(url + "/access", headers=self.member).raise_for_status()
        path.unlink()
        self.assertEqual(self.api.get(url + "/access", headers=self.member).status_code, 404)
        self.assertEqual(self.api.get(url + "/media").status_code, 404)
        path.touch()
        self.assertEqual(self.api.get(url, headers=self.member).status_code, 404)
        self.assertEqual(self.api.get(url + "/access", headers=self.member).status_code, 404)
        self.assertEqual(self.change_file(self.member, active).status_code, 409)
        missing, = self.library(self.member)["items"]
        self.assertIsNone(missing["size"])
        self.assertIn("原件", missing["reason"])
        path.write_bytes(b"original")
        self.change_file(self.member, active).raise_for_status()
        removed, = self.library(self.member, view="trash")["items"]
        path.unlink()
        self.assertEqual(self.change_file(self.member, removed, "restore").status_code, 409)
        self.assertEqual(self.library(self.member, view="trash")["count"], 1)

    def test_only_rendered_image_references_protect_an_attachment(self):
        image = self.upload(self.owner, "图.png", b"image")
        note = self.upload(self.owner, "示例.txt", b"txt")
        text = (f'<p>示例 task-upload/{note["id"]}</p>'
                f'<img alt="图" src="task-upload&#47;{image["id"]}">')
        self.api.post("/api/tasks", headers=self.owner, json=dict(
            self.task, description=text, attachment_ids=[image["id"], note["id"]])).raise_for_status()
        items = {item["id"]: item for item in self.library(self.owner)["items"]}
        self.assertIn("插图", items[image["id"]]["reason"])
        self.assertIsNone(items[note["id"]]["reason"])
        self.change_file(self.owner, items[note["id"]]).raise_for_status()
        self.assertEqual(self.api.get(self.path, headers=self.owner).json()["description"], text)

    def test_paging_only_rechecks_visible_files_and_detects_disk_changes(self):
        from app.modules.file_library import disk_size

        for size in range(1, 6):
            self.upload(self.owner, f"附件{size}.txt", bytes(size))
        page = self.library(self.owner, limit=2, order="size")
        self.assertEqual([x["size"] for x in page["items"]], [5, 4])
        directory = self.db.with_name(self.db.name + ".files")
        with patch("app.modules.file_library.disk_size", wraps=disk_size) as reads:
            second = self.library(self.owner, offset=2, limit=2, order="size")
            self.assertEqual([x["size"] for x in second["items"]], [3, 2])
            self.assertEqual(reads.call_count, 2)
            reads.reset_mock()
            self.assertEqual(self.library(self.owner, view="trash")["count"], 0)
            reads.assert_not_called()
        first = directory / page["items"][0]["id"].replace("-", "")
        first.unlink()
        updated = self.library(self.owner, order="size")
        self.assertEqual(updated["bytes"], 10)
        self.assertEqual([x["size"] for x in updated["items"]], [4, 3, 2, 1, None])
        # 原件被原地截断时，目录本身的时间戳不会变化。
        damaged = directory / updated["items"][0]["id"].replace("-", "")
        damaged.write_bytes(b"")
        updated = self.library(self.owner, order="size")
        self.assertEqual(updated["bytes"], 6)
        self.assertEqual([x["size"] for x in updated["items"]], [3, 2, 1, None, None])

    def test_disk_failure_defers_cleanup_without_repeating_permanent_deletion(self):
        from app.core.database import create_database
        from app.modules.task_files import clean_files

        file = self.upload(self.owner, "过期.mp4", b"video")
        path = self.db.with_name(self.db.name + ".files") / file["id"].replace("-", "")
        os.utime(path, (0, 0))
        active, = self.library(self.owner)["items"]
        self.change_file(self.owner, active).raise_for_status()
        removed, = self.library(self.owner, view="trash")["items"]
        with patch("pathlib.Path.unlink", side_effect=PermissionError), self.assertLogs(level="ERROR"):
            self.assertEqual(self.change_file(self.owner, removed, "purge").status_code, 202)
        self.assertTrue(path.exists())
        self.assertEqual(self.change_file(self.owner, removed, "purge").status_code, 404)
        engine = create_database(self.settings.DATABASE_URL)
        self.addCleanup(engine.dispose)
        clean_files(engine)
        self.assertFalse(path.exists())

    def test_permanent_deletion_reclaims_only_that_sources_originals_and_previews(self):
        directory = self.db.with_name(self.db.name + ".files")
        description = self.upload(self.owner, "任务.txt", b"keep")
        self.api.post("/api/tasks", headers=self.owner, json=dict(
            self.task, attachment_ids=[description["id"]])).raise_for_status()
        self.upload(self.owner, "未提交.txt", b"draft")
        keep = set(directory.iterdir())
        videos = [self.upload(self.member, name, b"clip") for name in ("回收.mov", "播放.mov")]
        entry_id = str(uuid4())
        self.api.post(self.entries, headers=self.member, files={"file": ("旧版.mov", b"legacy")},
                      data=dict(kind="comment", request_id=entry_id, version=1, text="记录",
                                attachment_ids=[file["id"] for file in videos])).raise_for_status()
        for original in set(directory.iterdir()) - keep:
            original.with_suffix(".mp4").write_bytes(b"preview")
        removed, = self.library(self.member, q="回收.mov")["items"]
        self.change_file(self.member, removed).raise_for_status()
        before = set(directory.iterdir())
        self.assertEqual(len(before - keep), 6)
        path = self.entries + "/" + entry_id
        self.assertEqual(self.api.delete(path + "?revision=1", headers=self.member).status_code, 409)
        self.assertEqual(set(directory.iterdir()), before)
        self.api.delete(path + "?revision=2", headers=self.member).raise_for_status()
        self.assertEqual(set(directory.iterdir()), keep)
        self.assertEqual(self.library(self.member, view="trash")["count"], 0)
        self.api.delete(self.path + "?version=1", headers=self.owner).raise_for_status()
        remaining, = directory.iterdir()
        self.assertEqual(remaining.read_bytes(), b"draft")

    def test_rejected_legacy_upload_does_not_leave_an_unlisted_original(self):
        self.api.post("/api/tasks", headers=self.owner, json=self.task).raise_for_status()
        response = self.api.post(self.entries, headers=self.reader, files={"file": ("视频.mov", b"clip")},
                                 data=dict(kind="comment", request_id=str(uuid4()), version=1, mention_ids=[999999]))
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.api.get(self.entries, headers=self.owner).json(), [])
        self.assertEqual(list(self.db.with_name(self.db.name + ".files").glob("*")), [])

    def test_deleting_a_comment_preserves_a_still_referenced_original(self):
        # 兼容旧数据中仍由其他来源引用同一磁盘原件的情况。
        shared = self.upload(self.owner, "共享.txt", b"shared")
        self.api.post("/api/tasks", headers=self.owner, json=dict(
            self.task, attachment_ids=[shared["id"]])).raise_for_status()
        entry_id = str(uuid4())
        self.entry(self.member, "comment", request_id=entry_id, text="引用").raise_for_status()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE task_entries SET disk_id=?, filename=? WHERE id=?",
                       (shared["id"].replace("-", ""), shared["filename"], entry_id.replace("-", "")))
            db.commit()
        self.api.delete(self.entries + "/" + entry_id + "?revision=1", headers=self.member).raise_for_status()
        self.assertEqual(self.api.get(self.uploads + "/" + shared["id"], headers=self.owner).content, b"shared")

    def test_failed_commit_keeps_pending_deletions_and_discards_new_upload(self):
        from sqlalchemy.exc import SQLAlchemyError

        self.upload(self.owner, "草稿.txt", b"original")
        directory = self.db.with_name(self.db.name + ".files")
        original, = directory.iterdir()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE task_files SET created_at=0")
            db.commit()
        with patch("sqlalchemy.orm.Session.commit", side_effect=SQLAlchemyError("commit failed")):
            with self.assertRaises(SQLAlchemyError):
                self.api.post(self.uploads, headers=self.member, files={"file": ("新文件.txt", b"new")})
        self.assertEqual(list(directory.iterdir()), [original])
        self.assertEqual(original.read_bytes(), b"original")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT id FROM task_files").fetchall(), [(original.name,)])

    def test_library_visibility_search_sizes_and_old_entries(self):
        file = self.upload(self.owner, "装配.zip", b"zip")
        self.api.post("/api/tasks", headers=self.owner, json=dict(
            self.task, attachment_ids=[file["id"]])).raise_for_status()
        self.upload(self.owner, "未发布.mp4", b"secret")
        self.api.post(self.entries, headers=self.member, files={"file": ("OLD.PNG", b"image")},
                      data=dict(kind="comment", request_id=str(uuid4()), version=1, text="图片")).raise_for_status()
        self.assertEqual(self.api.get("/api/files").status_code, 401)
        page = self.library(self.reader, order="size", limit=1)
        self.assertEqual((page["count"], page["bytes"]), (2, 8))
        old, = page["items"]
        self.assertEqual((old["filename"], old["legacy"], old["source"]), ("OLD.PNG", True, "comment"))
        self.assertTrue(old["reason"])
        self.assertEqual(self.library(self.reader, order="size", offset=1)["items"][0]["id"], file["id"])
        self.assertEqual(self.library(self.reader, q="算法联调", kind="image")["items"], [old])
        self.assertEqual(self.library(self.reader, q="未发布")["count"], 0)
        self.assertEqual(self.library(self.member, view="mine", q="old.p")["count"], 1)
        self.assertEqual(self.library(self.owner, view="staged")["bytes"], 6)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE users SET tenant_key='other' WHERE id=1")
            db.commit()
        self.assertEqual(self.library(self.reader)["count"], 0)

    def test_trash_revokes_access_and_restores_only_the_attachment(self):
        file = self.upload(self.owner, "附件.txt", b"file")
        self.api.post("/api/tasks", headers=self.owner, json=dict(
            self.task, attachment_ids=[file["id"]])).raise_for_status()
        item, = self.library(self.member)["items"]
        self.assertIsNone(item["reason"])
        path = self.uploads + "/" + file["id"]
        self.api.get(path + "/access", headers=self.owner).raise_for_status()
        self.assertEqual(self.change_file(self.reader, item).status_code, 403)
        self.change_file(self.member, item).raise_for_status()
        self.assertEqual(self.api.get(path + "/media").status_code, 404)
        self.assertEqual(self.api.get(path, headers=self.owner).status_code, 404)
        self.assertEqual(self.library(self.reader, view="trash")["count"], 0)
        task = self.api.get(self.path, headers=self.member).json()
        self.assertEqual((task["attachments"], task["version"]), ([], 2))
        trashed, = self.library(self.member, view="trash")["items"]
        edit = {**self.task, "version": 2, "done": False, "description": "新版说明"}
        edit.pop("id")
        self.api.put(self.path, headers=self.owner, json=edit).raise_for_status()
        self.assertEqual(self.change_file(self.member, trashed, "restore").status_code, 409)
        latest, = self.library(self.member, view="trash")["items"]
        self.change_file(self.member, latest, "restore").raise_for_status()
        task = self.api.get(self.path, headers=self.member).json()
        self.assertEqual((task["description"], task["version"], task["attachments"]), ("新版说明", 4, [file]))
        self.assertEqual(self.api.get(path, headers=self.reader).content, b"file")
        self.assertEqual(self.change_file(self.member, item).status_code, 409)

    def test_comment_file_protections_and_revision(self):
        image = self.upload(self.owner, "原理图.png", b"picture")
        self.api.post("/api/tasks", headers=self.owner, json=dict(
            self.task, description=f'<p><img src="task-upload/{image["id"]}"></p>',
            attachment_ids=[image["id"]])).raise_for_status()
        comment = self.upload(self.reader, "文档.pdf", b"doc")
        self.entry(self.reader, "comment", text="参考", attachment_ids=[comment["id"]]).raise_for_status()
        empty = self.upload(self.reader, "仅附件.pdf", b"only")
        self.entry(self.reader, "comment", attachment_ids=[empty["id"]]).raise_for_status()
        review = self.upload(self.member, "交付.mp4", b"submit")
        self.entry(self.member, "submit", attachment_ids=[review["id"]]).raise_for_status()
        for actor, name in [(self.owner, "原理图"), (self.reader, "仅附件"), (self.member, "交付")]:
            protected, = self.library(actor, q=name)["items"]
            self.assertTrue(protected["reason"])
            self.assertEqual(self.change_file(actor, protected).status_code, 403)
        item, = self.library(self.reader, q="文档")["items"]
        self.assertEqual(self.change_file(self.owner, item).status_code, 403)
        self.change_file(self.reader, item).raise_for_status()
        entry = self.api.get(self.entries, headers=self.owner).json()[0]
        self.assertEqual((entry["attachments"], entry["revision"]), ([], 2))
        trashed, = self.library(self.reader, view="trash")["items"]
        self.change_file(self.reader, trashed, "restore").raise_for_status()
        entry = self.api.get(self.entries, headers=self.owner).json()[0]
        self.assertEqual((entry["attachments"], entry["revision"]), ([comment], 3))
        self.entry(self.owner, "approve", 2).raise_for_status()
        self.api.patch(self.path + "/archive", headers=self.owner, json=dict(version=3, archived=True)).raise_for_status()
        archived, = self.library(self.reader, q="文档")["items"]
        self.assertIn("归档", archived["reason"])
        self.assertEqual(self.change_file(self.reader, archived).status_code, 403)

    def test_draft_trash_expiry_purge_and_media_cleanup(self):
        from app.core.database import create_database
        from app.modules.task_files import clean_files

        file = self.upload(self.owner, "演示.mp4", b"source")
        path = self.db.with_name(self.db.name + ".files") / file["id"].replace("-", "")
        preview = path.with_suffix(".mp4")
        preview.write_bytes(b"preview")
        item, = self.library(self.owner)["items"]
        self.change_file(self.owner, item).raise_for_status()
        self.assertEqual(self.api.post("/api/tasks", headers=self.owner,
                                      json=dict(self.task, attachment_ids=[file["id"]])).status_code, 422)
        engine = create_database(self.settings.DATABASE_URL)
        self.addCleanup(engine.dispose)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE task_files SET created_at=0")
            db.commit()
        clean_files(engine)
        self.assertTrue(path.exists())
        trashed, = self.library(self.owner, view="trash")["items"]
        self.change_file(self.owner, trashed, "restore").raise_for_status()
        restored, = self.library(self.owner, view="staged")["items"]
        self.change_file(self.owner, restored).raise_for_status()
        self.assertEqual(self.change_file(self.owner, trashed, "purge").status_code, 409)
        latest, = self.library(self.owner, view="trash")["items"]
        self.change_file(self.owner, latest, "purge").raise_for_status()
        self.assertFalse(path.exists())
        self.assertFalse(preview.exists())
        self.upload(self.member, "过期.txt", b"expire")
        other, = self.library(self.member)["items"]
        self.change_file(self.member, other).raise_for_status()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE file_trash SET removed_at=0")
            db.commit()
        clean_files(engine)
        self.assertEqual(self.library(self.member, view="trash")["count"], 0)
        self.assertEqual(list(path.parent.iterdir()), [])

    def test_editor_removals_restore_legacy_and_regular_files(self):
        self.api.post("/api/tasks", headers=self.owner, json=self.task).raise_for_status()
        regular = self.upload(self.member, "参数.txt", b"params")
        entry_id = str(uuid4())
        url = self.entries + "/" + entry_id
        self.api.post(self.entries, headers=self.member, files={"file": ("历史.txt", b"old")},
                      data=dict(request_id=entry_id, kind="comment", version=1, text="对照",
                                attachment_ids=[regular["id"]])).raise_for_status()
        self.api.put(url, headers=self.member, json=dict(
            revision=1, text="已更新", attachment_ids=[], remove_file=True)).raise_for_status()
        self.assertEqual(self.library(self.member, view="trash")["count"], 2)
        for name in ("历史", "参数"):
            item, = self.library(self.member, view="trash", q=name)["items"]
            self.change_file(self.member, item, "restore").raise_for_status()
        self.assertEqual(self.api.get(url + "/file", headers=self.owner).content, b"old")
        entry, = self.api.get(self.entries, headers=self.member).json()
        self.assertEqual((entry["text"], entry["revision"], entry["attachments"]), ("已更新", 4, [regular]))
        legacy, = self.library(self.member, q="历史")["items"]
        self.change_file(self.member, legacy).raise_for_status()
        self.assertEqual(self.api.get(url + "/file", headers=self.owner).status_code, 404)
        self.api.delete(url + "?revision=5", headers=self.member).raise_for_status()
        self.assertEqual(self.library(self.member, view="trash")["count"], 0)

    def test_restoring_blob_and_purge_requires_original_actor(self):
        file = self.upload(self.owner, "校准.txt", b"x")
        self.api.post("/api/tasks", headers=self.owner, json=dict(
            self.task, attachment_ids=[file["id"]])).raise_for_status()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE task_files SET content=?", (b"database",))
            db.commit()
        (self.db.with_name(self.db.name + ".files") / file["id"].replace("-", "")).unlink()
        url = self.uploads + "/" + file["id"]
        self.api.get(url + "/access", headers=self.member).raise_for_status()
        self.assertEqual(self.api.get(url + "/media").content, b"database")
        item, = self.library(self.member)["items"]
        self.assertEqual(item["size"], 8)
        self.change_file(self.member, item).raise_for_status()
        trashed, = self.library(self.owner, view="trash")["items"]
        self.assertFalse(trashed["can_purge"])
        self.assertEqual(self.change_file(self.owner, trashed, "purge").status_code, 403)
        self.change_file(self.owner, trashed, "restore").raise_for_status()
        self.assertEqual(self.api.get(self.uploads + "/" + item["id"], headers=self.reader).content, b"database")

    def test_restore_out_of_order_preserves_position_and_rechecks_rights(self):
        files = [self.upload(self.owner, f"{name}.txt", b"data") for name in "ABCD"]
        self.api.post("/api/tasks", headers=self.owner, json=dict(
            self.task, attachment_ids=[item["id"] for item in files])).raise_for_status()
        for name in ("A.txt", "C.txt"):
            item, = self.library(self.member, q=name)["items"]
            self.change_file(self.member, item).raise_for_status()
        stale, = self.library(self.member, q="C.txt", view="trash")["items"]
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE task_assignments SET assignee_id=1")
            db.commit()
        self.assertEqual(self.change_file(self.member, stale, "restore").status_code, 404)
        self.assertEqual(self.library(self.member, view="trash")["count"], 0)
        for name in ("C.txt", "A.txt"):
            item, = self.library(self.owner, q=name, view="trash")["items"]
            self.change_file(self.owner, item, "restore").raise_for_status()
        self.assertEqual(self.api.get(self.path, headers=self.owner).json()["attachments"], files)

    def test_purging_while_video_is_converting_does_not_leave_a_preview(self):
        from app.modules.video_preview import encode_preview

        file = self.upload(self.owner, "视频.mov", b"source")
        source = self.db.with_name(self.db.name + ".files") / file["id"].replace("-", "")
        item, = self.library(self.owner)["items"]
        self.change_file(self.owner, item).raise_for_status()
        removed, = self.library(self.owner, view="trash")["items"]

        def finish_conversion(*args, **kwargs):
            self.change_file(self.owner, removed, "purge").raise_for_status()
            source.with_suffix(".part.mp4").write_bytes(b"late preview")

        with patch("app.modules.video_preview.subprocess.run", side_effect=finish_conversion):
            encode_preview(source)
        self.assertEqual(list(source.parent.iterdir()), [])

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
        self.assertFalse((self.db.with_name(self.db.name + ".files") / file["id"].replace("-", "")).exists())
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
        self.assertFalse((self.db.with_name(self.db.name + ".files") / draft["id"].replace("-", "")).exists())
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
        self.assertEqual(self.library(self.owner, view="trash")["items"][0]["id"], old["id"])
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
