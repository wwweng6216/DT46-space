import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

import test_server
from app.core.database import create_database
from app.core.security import issue_token
from app.modules.task_notifications import queue_event
from app.modules.tasks import Assignment, Executor, Subtask, Task, TaskNotice
from app.modules.users.access import MemberAccess
from app.modules.users.models import Department, DepartmentMember, DirectoryMember, User
from app.scheduler import dispatch, enqueue_due


class NotificationTests(unittest.TestCase):
    client = test_server.ServerTests.client
    today = date(2027, 1, 10)

    def setUp(self):
        test_server.ServerTests.setUp(self)
        self.api = self.enterContext(self.client())
        self.engine = create_database(self.settings.DATABASE_URL)
        self.addCleanup(self.engine.dispose)
        with Session(self.engine) as db:
            roles = ["member", "member", "member", "member", "leader", "leader", "captain", "member"]
            for uid, role in enumerate(roles, 1):
                db.add(User(id=uid, tenant_key="school", name=str(uid), open_id=str(uid), role=role))
            group = Department(name="视觉", tenant_key="school", open_department_id="vision")
            db.add(group)
            db.flush()
            db.add_all(DirectoryMember(user_id=uid) for uid in range(1, 9))
            db.add(DepartmentMember(user_id=2, department_id=group.id))
            db.add(MemberAccess(user_id=5, managed_groups=[group.public_id]))
            db.add(Task(sequence=1, id=uuid4(), title="联调", group="视觉", priority="高", owner_id=1,
                        due=self.today, done=False))
            db.flush()
            db.add(Assignment(task_sequence=1, assignee_id=2))
            db.add_all(Executor(task_sequence=1, user_id=uid) for uid in (3, 4, 8))
            for uid in (3, 4):
                db.add(Subtask(id=uuid4(), title=str(uid), task_sequence=1, assignee_id=uid, position=uid,
                               done=uid == 4))
            db.commit()

    def inbox(self, uid):
        headers = {"Authorization": f"Bearer {issue_token(self.settings, uid)}"}
        response = self.api.get("/api/inbox", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        return [item["action"] for item in response.json()["items"]]

    def test_due_reminders_deduplicate_and_recheck_roles(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda day: enqueue_due(self.engine, day), [self.today] * 2))
        for uid in range(1, 9):
            self.assertEqual(self.inbox(uid), ["任务今日截止"] if uid in (2, 3, 8) else [])
        with patch("app.scheduler.authorize_app"), patch("app.scheduler.send_task_card") as send:
            dispatch(self.engine, self.settings)
            send.assert_not_called()
            self.settings.FEISHU_NOTIFICATIONS_ENABLED = True
            dispatch(self.engine, self.settings)
            self.assertCountEqual([call.kwargs["recipient"] for call in send.call_args_list], ["2", "3", "8"])
            send.reset_mock()
            tomorrow = self.today + timedelta(days=1)
            for _ in range(2):
                enqueue_due(self.engine, tomorrow)
            for uid in range(1, 9):
                self.assertEqual(self.inbox(uid).count("任务已逾期"), int(uid in (2, 3, 5, 7, 8)))
            with Session(self.engine) as db:
                db.get(MemberAccess, 5).managed_groups = []
                db.scalar(select(Subtask).filter_by(assignee_id=3)).done = True
                db.commit()
            dispatch(self.engine, self.settings)
            dispatch(self.engine, self.settings)
            self.assertCountEqual([call.kwargs["recipient"] for call in send.call_args_list], ["2", "7", "8"])
            self.assertTrue(all(call.kwargs["heading"] == "任务已逾期" for call in send.call_args_list))
        with Session(self.engine) as db:
            self.assertIsNone(db.scalar(select(TaskNotice.id).where(TaskNotice.next_attempt.is_not(None))))

    def test_event_rollback_and_directory_removal(self):
        self.settings.FEISHU_NOTIFICATIONS_ENABLED = True
        with Session(self.engine) as db:
            queue_event(db, 1, [2], "回滚事件")
            db.flush()
            db.rollback()
            queue_event(db, 1, [3, 3, 4], "退回了成果")
            db.delete(db.get(DirectoryMember, 4))
            db.commit()
        with patch("app.scheduler.authorize_app"), patch("app.scheduler.send_task_card") as send:
            dispatch(self.engine, self.settings)
            dispatch(self.engine, self.settings)
            send.assert_called_once()
            self.assertEqual(send.call_args.kwargs["recipient"], "3")
            self.assertEqual(send.call_args.kwargs["heading"], "退回了成果")
