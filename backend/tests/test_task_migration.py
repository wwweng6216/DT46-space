import unittest
from datetime import date
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import test_server
from app.core.database import Base, create_database
from app.core.security import issue_token
from app.main import create_app
from app.modules.field import Fault
from app.modules.planning import Dependency, TaskStart
from app.modules.requests import CooperationRequest, RequestEvent, RequestPart
from app.modules.research import Project, ProjectMember, ProjectTask, Registration, Season, Vehicle
from app.modules.task_files import TaskFile
from app.modules.task_migration import ArchivedDependency, RequestTask, migrated_children, parent_sequence
from app.modules.tasks import Assignment, Executor, Subtask, Task, TaskEntry, TaskInfo, TaskProgress
from app.modules.users.models import DirectoryMember, User


class MigrationTests(unittest.TestCase):
    setUp = test_server.ServerTests.setUp

    def client(self):
        return TestClient(create_app(self.settings))

    def test_upgrade_twice_then_delete(self):
        engine = create_database(self.settings.DATABASE_URL)
        self.addCleanup(engine.dispose)
        new = {model.__table__ for model in (RequestTask, Executor, Subtask, TaskFile, TaskInfo)}
        Base.metadata.create_all(engine, tables=[table for table in Base.metadata.sorted_tables if table not in new])
        fields = dict(title="联调", priority="高", due=date(2027, 1, 3))
        request, pending, entry = uuid4(), uuid4(), uuid4()
        with Session(engine) as db:
            db.add_all(User(id=uid, name=str(uid), open_id=str(uid), tenant_key="school") for uid in range(1, 4))
            db.add(Season(id=1, tenant_key="school", name="赛季"))
            db.flush()
            db.add(Project(id=1, season_id=1, name="项目"))
            db.add_all(Task(sequence=i, id=uuid4(), owner_id=1, group="组", done=i >= 3, **fields)
                       for i in range(1, 5))
            for key in (request, pending):
                db.add(CooperationRequest(id=key, tenant_key="school", requester_id=1, origin_id="project:1",
                                          origin_name="项目", description="说明", filename="原件", content=b"original",
                                          created_at=100, **fields))
            db.flush()
            db.add_all(Assignment(task_sequence=i, assignee_id=uid) for i, uid in [(2, 3), (3, 2), (4, 3)])
            db.add_all(RequestPart(request_id=request, target_id=str(i), target_name=f"组{i}", task_sequence=i,
                                   due=fields["due"], status="accepted") for i in (3, 4))
            db.add(RequestPart(request_id=pending, target_id="a", target_name="待分配", due=fields["due"]))
            db.add(RequestEvent(id=uuid4(), request_id=request, actor_id=1, kind="approve", version=4, created_at=150))
            db.add(TaskEntry(id=entry, author_id=3, task_sequence=4, assignee_id=3, kind="submit", text="提交",
                             filename="结果", content=b"test", created_at=125))
            db.flush()
            db.add_all(ProjectTask(task_sequence=i, project_id=1, dispatched=False, vehicle_ids=[i]) for i in (2, 3, 4))
            db.flush()
            db.add_all(Dependency(source=2, task=i) for i in (3, 4))
            db.add(TaskStart(task_sequence=4, start=date(2027, 1, 1)))
            db.commit()

        for _ in range(2):
            with self.client() as client, Session(engine) as db:
                seq = db.get(RequestTask, request).task_sequence
                self.assertEqual(parent_sequence(db, 4), seq)
                self.assertEqual(set(db.scalars(migrated_children())), {3, 4})
                self.assertEqual(db.get(Assignment, 1).assignee_id, 1)
                self.assertEqual(db.get(Assignment, 2).assignee_id, 3)
                self.assertEqual(db.get(Assignment, seq).assignee_id, 2)
                self.assertEqual(db.get(Assignment, db.get(RequestTask, pending).task_sequence).assignee_id, 1)
                self.assertTrue(db.get(Task, seq).done)
                self.assertEqual(db.get(TaskInfo, seq).description, "说明")
                self.assertEqual(db.scalars(select(Executor.user_id)).all(), [3])
                rows = select(Subtask.title, Subtask.assignee_id, Subtask.done).filter_by(task_sequence=seq)
                self.assertEqual(db.execute(rows.order_by(Subtask.position)).all(), [("组3", 2, True), ("组4", 3, True)])
                self.assertEqual(db.get(ProjectTask, seq).vehicle_ids, [3, 4])
                self.assertEqual(db.get(TaskStart, seq).start, date(2027, 1, 1))
                self.assertEqual(db.scalars(select(Dependency.task)).all(), [seq])
                self.assertEqual(db.get(TaskEntry, entry).content, b"test")
                self.assertEqual(db.scalars(select(TaskEntry.created_at).filter_by(task_sequence=seq)
                                            .order_by(TaskEntry.created_at)).all(), [100, 125, 150])
                self.assertEqual(db.scalars(select(TaskFile.content).filter_by(task_sequence=seq)).all(), [b"original"])
                self.assertEqual(db.get(CooperationRequest, request).content, b"original")
                self.assertEqual(db.connection().exec_driver_sql("PRAGMA foreign_key_check").all(), [])
                headers = {"Authorization": f"Bearer {issue_token(self.settings, 1)}"}
                child = f"/api/tasks/1/{db.get(Task, 4).id}"
                self.assertEqual(client.get(child, headers=headers).json()["id"], str(request))
                history = client.get(child + "/entries", headers=headers).json()
                self.assertIn(str(entry), [row["id"] for row in history])
                self.assertEqual(client.get(f"{child}/entries/{entry}/file", headers=headers).content, b"test")
                write = client.post(child + "/entries", headers=headers, data=dict(
                    request_id=str(uuid4()), version=1, kind="comment", text="旧链接",
                ))
                self.assertEqual(write.status_code, 404, write.text)
                response = client.post(f"/api/requests/{request}/actions", headers=headers,
                                       json=dict(request_id=str(uuid4()), kind="approve", version=1))
                self.assertEqual(response.status_code, 409, response.text)
        with Session(engine) as db:
            db.delete(db.get(Task, seq))
            db.commit()
        with self.client(), Session(engine) as db:
            self.assertIsNone(db.get(RequestTask, request).task_sequence)
            self.assertEqual(set(db.scalars(migrated_children())), {3, 4})

    def test_review_parent_can_be_approved(self):
        engine = create_database(self.settings.DATABASE_URL)
        self.addCleanup(engine.dispose)
        fields = dict(title="提交成果", priority="中", due=date(2027, 1, 1))
        key = uuid4()
        with self.client(), Session(engine) as db:
            db.add(User(id=1, name="发起人", tenant_key="school", open_id="owner"))
            db.add(User(id=2, name="负责人", tenant_key="school", open_id="worker"))
            db.flush()
            db.add(CooperationRequest(id=key, tenant_key="school", requester_id=1, origin_name="视觉",
                                      origin_id="origin", description="说明", **fields))
            db.add(Task(sequence=1, id=uuid4(), owner_id=1, group="机械", done=False, **fields))
            db.flush()
            db.add(Assignment(task_sequence=1, assignee_id=2))
            db.add(TaskProgress(task_sequence=1, stage="review"))
            db.add(RequestPart(request_id=key, target_id="a", target_name="机械", due=fields["due"],
                               task_sequence=1, status="accepted"))
            db.commit()
        with self.client() as client:
            headers = {"Authorization": f"Bearer {issue_token(self.settings, 1)}"}
            task = client.get(f"/api/tasks/legacy/{key}", headers=headers).json()
            self.assertEqual(task["stage"], "review")
            self.assertTrue(task["subtasks"][0]["done"])
            result = client.post(f"/api/tasks/1/{key}/entries", headers=headers, data=dict(
                request_id=str(uuid4()), version=task["version"], kind="approve",
            ))
            self.assertEqual(result.status_code, 200, result.text)
            self.assertTrue(result.json()["done"])

    def test_multiple_projects_rewire_cycles_and_follow_parent(self):
        engine = create_database(self.settings.DATABASE_URL)
        self.addCleanup(engine.dispose)
        key = uuid4()
        fields = dict(priority="高", due=date(2027, 1, 15))
        children = (1, 3, 4, 6)
        with self.client(), Session(engine) as db:
            db.connection().exec_driver_sql("DROP TABLE project_tasks")
            db.connection().exec_driver_sql("""
                CREATE TABLE project_tasks (
                    task_sequence INTEGER PRIMARY KEY REFERENCES task_assignments(task_sequence) ON DELETE CASCADE,
                    project_id INTEGER NOT NULL REFERENCES projects(id), dispatched BOOLEAN NOT NULL,
                    vehicle_ids JSON NOT NULL
                )
            """)
            db.add(User(id=1, name="队长", tenant_key="school", open_id="owner", role="captain"))
            db.add(User(id=2, name="负责人", tenant_key="school", open_id="worker"))
            db.add(Season(id=1, tenant_key="school", name="赛季"))
            db.add(Vehicle(id=1, tenant_key="school", code="车"))
            db.flush()
            db.add(DirectoryMember(user_id=2))
            db.add_all(Project(id=i, season_id=1, name=f"项目{i}") for i in (1, 2))
            db.add(CooperationRequest(id=key, tenant_key="school", requester_id=1, origin_id="project:1",
                                      origin_name="项目1", title="合并后", description="说明", **fields))
            db.add_all(Task(sequence=i, id=uuid4(), owner_id=1, group="组", title=f"原任务{i}",
                            done=i in children, **fields) for i in range(1, 7))
            db.flush()
            db.add(Registration(id=1, vehicle_id=1, project_id=2))
            db.add(ProjectMember(project_id=2, user_id=2, access="manage", lead=True))
            db.add_all(Assignment(task_sequence=i, assignee_id=2) for i in range(1, 7))
            db.add_all(RequestPart(request_id=key, target_id=str(i), target_name=f"组{i}", task_sequence=i,
                                   due=fields["due"], status="accepted") for i in children)
            db.add(TaskEntry(id=uuid4(), task_sequence=1, author_id=1, assignee_id=2, kind="approve", text="通过"))
            db.flush()
            db.connection().exec_driver_sql(
                "INSERT INTO project_tasks(task_sequence, project_id, dispatched, vehicle_ids) VALUES (?, ?, 0, ?)",
                [(i, 1 if i <= 3 else 2, "[1]" if i == 6 else "[]") for i in range(1, 7)],
            )
            db.add(Fault(id=1, vehicle_id=1, task_sequence=6, description="修复"))
            db.add(TaskStart(task_sequence=6, start=date(2027, 1, 11)))
            for source, target in [(1, 2), (2, 3), (4, 5), (5, 6), (1, 3)]:
                db.add(Dependency(source=source, task=target))
            db.commit()
        headers = {"Authorization": f"Bearer {issue_token(self.settings, 1)}"}
        for _ in range(2):
            with self.client() as client, Session(engine) as db:
                client.headers.update(headers)
                seq = db.get(RequestTask, key).task_sequence
                self.assertEqual(db.get(ProjectTask, 4).parent_sequence, seq)
                self.assertIsNone(db.get(ProjectTask, 6))
                skipped = select(ArchivedDependency.source, ArchivedDependency.task, ArchivedDependency.reason)
                self.assertCountEqual(db.execute(skipped).all(), [(2, 3, "cycle"), (5, 6, "cycle"), (1, 3, "self")])
                projects = client.get("/api/research").json()["projects"]
                for project in projects:
                    self.assertEqual((project["task_count"], project["done_count"]), (2, 1))
                    linked = [item for item in project["tasks"] if item["task"]["id"] == str(key)]
                    self.assertEqual(len(linked), 1)
                    self.assertEqual(linked[0]["vehicle_ids"], [1] if project["id"] == 2 else [])
                    plan = client.get(f"/api/research/projects/{project['id']}/plan").json()
                    merged, = [task for task in plan["tasks"] if task["id"] == str(key)]
                    self.assertEqual(merged["title"], "合并后")
                    self.assertTrue(merged["done"])
                    self.assertEqual(merged["start"], "2027-01-11" if project["id"] == 2 else None)
                    other, = [task for task in plan["tasks"] if task["id"] != str(key)]
                    self.assertEqual(other["predecessors"], [merged["sequence"]])
                weekly = client.get("/api/research/weekly").json()["projects"]
                self.assertCountEqual([(item["id"], item["accepted"]) for item in weekly], [(1, 1), (2, 1)])
                self.assertEqual(db.get(Fault, 1).task_sequence, 4)
                fault = client.get("/api/research/projects/2/field").json()["faults"][0]
                self.assertEqual(fault["task"], {"task_id": str(key), "owner_id": 1})
                hidden = client.post("/api/research/projects/2/links", json=dict(
                    version=1, task_version=1, task_id=str(db.get(Task, 4).id), owner_id=1,
                ))
                self.assertEqual(hidden.status_code, 404, hidden.text)
        with self.client() as client:
            client.headers.update(headers)
            ref = dict(task_id=str(key), owner_id=1)
            client.post("/api/research/projects/2/links", json=dict(
                version=1, task_version=1, vehicle_ids=[1], **ref,
            )).raise_for_status()
            client.put("/api/research/projects/2/faults/1", json=dict(
                version=2, task=ref, severity="normal", owner_id=2, module="视觉", reproduction="检查",
            )).raise_for_status()
            client.post(f"/api/tasks/1/{key}/entries", data=dict(
                request_id=str(uuid4()), version=1, kind="reopen",
            )).raise_for_status()
            self.assertEqual([p["done_count"] for p in client.get("/api/research").json()["projects"]], [0, 0])
            self.assertEqual(client.get("/api/research/weekly").json()["projects"], [])
            client.delete(f"/api/tasks/1/{key}?version=2").raise_for_status()
        with self.client() as client, Session(engine) as db:
            client.headers.update(headers)
            self.assertEqual([p["task_count"] for p in client.get("/api/research").json()["projects"]], [1, 1])
            self.assertIsNone(db.get(Fault, 1).task_sequence)
            self.assertIsNone(db.scalar(select(Dependency.id)))
            self.assertIsNone(db.scalar(select(TaskStart.task_sequence)))
            self.assertEqual(db.connection().exec_driver_sql("PRAGMA foreign_key_check").all(), [])
