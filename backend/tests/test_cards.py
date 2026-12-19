import json
import sqlite3
import unittest
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from os import urandom
from time import monotonic, time
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.core.database import create_database
from app.modules.cards import decrypt_callback

if __package__:
    from . import test_server
else:
    import test_server


class CardTests(unittest.TestCase):
    client = test_server.ServerTests.client
    login = test_server.ServerTests.login
    captain = test_server.ServerTests.captain
    auth = test_server.ServerTests.auth
    sync_directory = test_server.ServerTests.sync_directory
    task = test_server.ServerTests.task
    path = "/api/feishu/cards"

    def setUp(self):
        test_server.ServerTests.setUp(self)
        self.settings.FEISHU_NOTIFICATIONS_ENABLED = True
        self.settings.FEISHU_CARD_ACTIONS_ENABLED = True
        self.settings.FEISHU_VERIFICATION_TOKEN = "callback-test-token"
        self.settings.FEISHU_ENCRYPT_KEY = "test key"
        self.enterContext(patch("app.main.start_scheduler"))
        self.engine = create_database(self.settings.DATABASE_URL)
        with patch("app.main.create_database", return_value=self.engine):
            self.api = self.enterContext(self.client())
        _, self.fields, messages, deliver = test_server.ServerTests.notification_setup(self, self.api)
        self.api.post("/api/tasks", json=self.fields).raise_for_status()
        deliver()
        self.card = json.loads(messages[0]["content"])
        self.entries = "/api/tasks/1/" + self.task["id"] + "/entries"
        self.admin = self.api.headers.pop("Authorization")

    def event(self, kind="start", text="", *, card=None):
        elements = (card or self.card)["body"]["elements"]
        controls = [child for elem in elements for child in elem.get("elements", [elem])]
        value = next(behavior["value"] for item in controls for behavior in item.get("behaviors", [])
                     if behavior.get("value", {}).get("kind") == kind)
        return {
            "schema": "2.0",
            "header": {"event_type": "card.action.trigger", "event_id": uuid4().hex,
                       "app_id": "cli_test", "tenant_key": "school", "token": "callback-test-token"},
            "event": {"operator": {"tenant_key": "school", "open_id": "ou_456"},
                      "action": {"tag": "button", "value": dict(value), "form_value": {"text": text}}},
        }

    def callback(self, payload, *, signed=True, age=0, tamper=False):
        iv = urandom(16)
        cipher = Cipher(algorithms.AES(sha256(b"test key").digest()), modes.CBC(iv)).encryptor()
        padder = padding.PKCS7(128).padder()
        padded = padder.update(json.dumps(payload).encode()) + padder.finalize()
        encrypted = b64encode(iv + cipher.update(padded) + cipher.finalize()).decode()
        body = json.dumps({"encrypt": encrypted}).encode()
        timestamp = str(int(time()) - age)
        nonce = uuid4().hex
        headers = {"Content-Type": "application/json"}
        if signed:
            headers.update({
                "X-Lark-Request-Timestamp": timestamp, "X-Lark-Request-Nonce": nonce,
                "X-Lark-Signature": sha256((timestamp + nonce + "test key").encode() + body).hexdigest(),
            })
        return self.api.post(self.path, content=body + (b" " if tamper else b""), headers=headers)

    def history(self):
        return self.api.get(self.entries, headers={"Authorization": self.admin}).json()

    def test_challenge_and_disabled_configuration(self):
        # 飞书《接收回调》提供的独立 AES 测试向量。
        self.assertEqual(decrypt_callback("P37w+VZImNgPEO1RBhJ6RtKl7n6zymIbEG1pReEzghk=", "test key"),
                         b"hello world")
        payload = {"type": "url_verification", "challenge": "confirm", "token": "callback-test-token"}
        self.assertEqual(self.callback(payload, signed=False).json(), {"challenge": "confirm"})
        self.assertEqual(self.api.post(self.path, json=payload).status_code, 403)
        self.assertEqual(self.callback({**payload, "token": "wrong"}, signed=False).status_code, 403)
        self.settings.FEISHU_CARD_ACTIONS_ENABLED = False
        self.assertEqual(self.callback(payload).status_code, 404)
        self.settings.FEISHU_CARD_ACTIONS_ENABLED = True
        self.settings.FEISHU_ENCRYPT_KEY = ""
        self.assertEqual(self.callback(payload).status_code, 404)

    def test_signed_actions_update_card_and_share_web_history(self):
        self.assertFalse(self.card["config"]["enable_forward"])
        self.assertEqual(self.card["schema"], "2.0")
        elements = self.card["body"]["elements"]
        attachment = next(item for item in elements if item.get("text", {}).get("content") == "添加附件")
        self.assertEqual(attachment["behaviors"][0]["default_url"],
                         "http://127.0.0.1:5173/tasks?task=1/" + self.task["id"] + "&action=submit")
        start = self.event()
        started = self.callback(start).json()
        self.assertEqual(self.callback(start).json(), started)
        self.assertEqual(started["card"]["type"], "raw")
        card = started["card"]["data"]
        self.assertEqual(card["header"]["title"]["content"], "进行中")
        self.assertEqual(self.callback(self.event("submit", "旧卡")).json()["toast"]["type"], "error")
        progress = self.event("comment", "已装车", card=card)
        updated = self.callback(progress).json()
        self.assertEqual(self.callback(progress).json(), updated)
        progress["event"]["action"]["form_value"]["text"] = "另一条进度"
        self.assertEqual(self.callback(progress).json()["toast"]["type"], "error")
        submission = self.event("submit", "https://example.org/report", card=updated["card"]["data"])
        result = self.callback(submission).json()
        self.assertEqual(self.callback(submission).json(), result)
        final = result["card"]["data"]
        self.assertEqual(final["header"]["title"]["content"], "等待验收")
        self.assertFalse(any(element["tag"] == "form" for element in final["body"]["elements"]))
        self.assertEqual([(entry["kind"], entry["text"]) for entry in self.history()],
                         [("start", ""), ("comment", "已装车"), ("submit", "https://example.org/report")])

    def test_challenge_bypasses_write_queue_and_busy_callbacks_can_retry(self):
        writer = self.api.app.state.writer
        event = self.event()
        self.api.portal.call(writer.acquire)
        try:
            payload = {"type": "url_verification", "challenge": "ready", "token": "callback-test-token"}
            start = monotonic()
            self.assertEqual(self.callback(payload, signed=False).json(), {"challenge": "ready"})
            self.assertLess(monotonic() - start, 1)
            start = monotonic()
            self.assertEqual(self.callback(event).json()["toast"]["type"], "error")
            self.assertLess(monotonic() - start, 3)
        finally:
            self.api.portal.call(writer.release)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("BEGIN IMMEDIATE")
            start = monotonic()
            self.assertEqual(self.callback(event).json()["toast"]["type"], "error")
            self.assertLess(monotonic() - start, 3)
        with self.engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one(), 10000)
        self.assertEqual(self.history(), [])
        self.assertEqual(self.callback(event).json()["toast"]["type"], "success")
        self.assertEqual(len(self.history()), 1)

    def test_direct_submit_and_validation(self):
        for invalid in ["  ", "字" * 1001]:
            response = self.callback(self.event("submit", invalid)).json()
            self.assertEqual(response["toast"]["type"], "error")
            self.assertNotIn("card", response)
        self.assertEqual(self.history(), [])
        result = self.callback(self.event("submit", "装配完成")).json()
        self.assertEqual(result["toast"]["type"], "success")
        self.assertEqual(self.history()[0]["text"], "装配完成")

    def test_concurrent_retry_and_recreated_task(self):
        event = self.event("comment", "安装中")
        with ThreadPoolExecutor(max_workers=3) as pool:
            replies = list(pool.map(self.callback, [event] * 3))
        self.assertEqual([r.json()["toast"]["type"] for r in replies], ["success"] * 3)
        self.assertEqual(len(self.history()), 1)
        headers = {"Authorization": self.admin}
        path = "/api/tasks/" + self.task["id"]
        self.api.delete(path, params={"version": 1}, headers=headers).raise_for_status()
        self.api.post("/api/tasks", json=self.fields, headers=headers).raise_for_status()
        # 重建后任务编号、版本和负责人相同，但旧通知已失效。
        self.assertEqual(self.callback(event).json()["toast"]["type"], "error")
        self.assertEqual(self.callback(self.event()).json()["toast"]["type"], "error")
        self.assertEqual(self.history(), [])

    def test_untrusted_callbacks_cannot_write(self):
        for options in [{"signed": False}, {"age": 360}, {"tamper": True}]:
            self.assertEqual(self.callback(self.event(), **options).status_code, 403)
        for key, value in [("event_type", "card.action.trigger_v1"), ("app_id", "other"),
                           ("token", "wrong"), ("tenant_key", "other"), ("event_id", "")]:
            event = self.event()
            event["header"][key] = value
            self.assertEqual(self.callback(event).status_code, 403)
        event = self.event()
        event["event"]["operator"]["tenant_key"] = "other"
        self.assertEqual(self.callback(event).status_code, 403)
        event = self.event()
        event["event"]["action"]["value"]["kind"] = "approve"
        self.assertEqual(self.callback(event).status_code, 403)
        self.assertEqual(self.history(), [])

    def test_recipient_and_revocation_checked_before_replay(self):
        event = self.event("comment", "已调试")
        stranger = self.event()
        stranger["event"]["operator"]["open_id"] = "ou_123"
        self.assertEqual(self.callback(stranger).json()["toast"]["type"], "error")
        self.assertEqual(self.callback(event).json()["toast"]["type"], "success")
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE users SET active=0 WHERE open_id='ou_456'")
            db.commit()
            self.assertEqual(self.callback(event).json()["toast"]["type"], "error")
            self.assertEqual(self.callback(self.event()).json()["toast"]["type"], "error")
            db.execute("UPDATE users SET active=1 WHERE open_id='ou_456'")
            db.commit()
        edit = {**self.fields, "version": 1, "done": False, "assignee_id": None}
        task_id = edit.pop("id")
        self.api.put("/api/tasks/" + task_id, json=edit, headers={"Authorization": self.admin}).raise_for_status()
        self.assertEqual(self.callback(event).json()["toast"]["type"], "error")
        self.assertEqual(self.callback(self.event()).json()["toast"]["type"], "error")
        self.assertEqual(len(self.history()), 1)
