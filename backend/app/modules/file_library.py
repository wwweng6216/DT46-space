"""按来源权限汇总任务附件和报销凭证。回收站只处理任务附件。"""
import re
import shutil
from html.parser import HTMLParser
from os.path import splitext
from time import time
from typing import Literal, NamedTuple
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import String, bindparam, func, literal, or_, select, union_all
from sqlalchemy.orm import Session, aliased

from app.modules.expenses import evidence_metadata
from app.modules.requests import RequestPart
from app.modules.research import ProjectTask
from app.modules.task_files import (
    STAGING_TIME, TRASH_TIME, VIDEO_TYPES, FileTrash, TaskFile, active_file, commit_files, disk_size,
    storage_dir, trash_entry_file, trash_file,
)
from app.modules.tasks import (
    Assignment, Task, TaskArchive, TaskEntry, TaskInfo, managed_sequences, review_condition, schedule_only,
)
from app.modules.users.access import audit, grants
from app.modules.users.models import User

View = Literal["all", "mine", "expenses", "staged", "trash"]
FileKind = Literal["image", "video", "document", "archive", "other"]
Action = Literal["trash", "restore", "purge"]


class FileChange(BaseModel):
    version: str = Field(min_length=1, max_length=150)
    legacy: bool


def file_kind(name: str) -> FileKind:
    suffix = splitext(name)[1].lower()
    if suffix in VIDEO_TYPES:
        return "video"
    if suffix in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"}:
        return "image"
    if suffix in {".zip", ".rar", ".7z", ".tar", ".gz", ".xz", ".bz2"}:
        return "archive"
    if suffix in {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv", ".md"}:
        return "document"
    return "other"


def file_query(db, user, now, file_id=None, legacy=False):
    # 单附件的公开编号为协作记录 ID。length(BLOB) 只取大小，不把文件内容读入列表。
    uploads = select(
        TaskFile.id, TaskFile.filename, TaskFile.uploader_id, TaskFile.created_at, TaskFile.task_sequence,
        TaskFile.entry_id, TaskFile.id.label("disk_id"), func.length(TaskFile.content).label("stored_size"),
        literal(False).label("legacy"), FileTrash.removed_at, FileTrash.removed_by,
    ).outerjoin(FileTrash, FileTrash.file_id == TaskFile.id)
    singles = select(
        TaskEntry.id, TaskEntry.filename, TaskEntry.author_id.label("uploader_id"), TaskEntry.created_at,
        TaskEntry.task_sequence, TaskEntry.id.label("entry_id"), TaskEntry.disk_id,
        func.length(TaskEntry.content).label("stored_size"), literal(True).label("legacy"),
        literal(None).label("removed_at"), literal(None).label("removed_by"),
    ).where(TaskEntry.filename.is_not(None))
    if file_id is None:
        files = union_all(uploads, singles).subquery()
    elif legacy:
        files = singles.where(TaskEntry.id == file_id).subquery()
    else:
        files = uploads.where(TaskFile.id == file_id).subquery()
    f = files.c
    owner = aliased(User)
    author = aliased(User)
    remover = aliased(User)
    staged = (f.task_sequence.is_(None) & (f.uploader_id == user.id)
              & (f.removed_at.is_not(None) | (f.created_at >= now - STAGING_TIME)))
    # 旧需求的子任务只作为别名，历史附件由迁移后的父任务提供。
    children = select(RequestPart.task_sequence).where(RequestPart.task_sequence.is_not(None))
    published = ((owner.tenant_key == user.tenant_key) & Task.sequence.not_in(children)
                 & or_(f.entry_id.is_(None), author.tenant_key == user.tenant_key))
    query = (
        select(files, User.name.label("uploader"), Task.id.label("task_id"), Task.owner_id, Task.title,
               Task.version.label("task_version"), TaskArchive.archived_at, Assignment.assignee_id,
               ProjectTask.dispatched, review_condition(db, user).label("reviewer"),
               Task.sequence.in_(managed_sequences(db, user)).label("managed"),
               TaskEntry.kind, TaskEntry.revision, TaskEntry.author_id, remover.name.label("remover"))
        .select_from(files)
        .join(User, User.id == f.uploader_id)
        .outerjoin(Task, Task.sequence == f.task_sequence)
        .outerjoin(owner, owner.id == Task.owner_id)
        .outerjoin(TaskArchive, TaskArchive.task_sequence == Task.sequence)
        .outerjoin(Assignment, Assignment.task_sequence == Task.sequence)
        .outerjoin(ProjectTask, ProjectTask.task_sequence == Task.sequence)
        .outerjoin(TaskEntry, (TaskEntry.id == f.entry_id) & (TaskEntry.task_sequence == f.task_sequence))
        .outerjoin(author, author.id == TaskEntry.author_id)
        .outerjoin(remover, remover.id == f.removed_by)
        .where(User.tenant_key == user.tenant_key, staged | published,
               or_(f.removed_at.is_(None), f.removed_at > now - TRASH_TIME))
    )
    return query


def edit_denial(row, user):
    if row.entry_id:
        if row.kind != "comment" or not row.revision:
            return "验收和系统记录受保护"
        if row.author_id != user.id:
            return "仅评论作者可移除"
    elif row.task_id:
        restricted = schedule_only(row.dispatched, row.managed, row.reviewer, row.assignee_id, user.id)
        if restricted or not (row.reviewer or row.managed or row.assignee_id == user.id):
            return "仅可编辑任务描述的成员能移除"
    return None


class SourceHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images = set()
        self.has_text = False

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            self.images.update(value for name, value in attrs if name == "src")

    def handle_data(self, data):
        if data.strip():
            self.has_text = True


def source_content(text, count):
    # 与前端 isRichContent 一致。普通文字中提到的上传路径不是插图。
    if not re.match(r"<(p|ul|ol|blockquote|pre|img)\b", text, re.I):
        return set(), bool(text.strip()), count
    parser = SourceHTML()
    parser.feed(text)
    parser.close()
    return parser.images, parser.has_text, count


description_text = select(TaskInfo.task_sequence, TaskInfo.description).where(
    TaskInfo.task_sequence.in_(bindparam("sequences", expanding=True)))
attachment_count = select(func.count()).where(
    active_file(), TaskFile.entry_id == TaskEntry.id).scalar_subquery()
entry_text = select(TaskEntry.id, TaskEntry.text, TaskEntry.filename, attachment_count).where(
    TaskEntry.id.in_(bindparam("entries", expanding=True)))


def source_context(db, rows):
    """只为当前页读取正文。同一评论的旧单附件和新多附件一起计数。"""
    rows = [row for row in rows if row.removed_at is None and row.archived_at is None]
    entries = {row.entry_id for row in rows if row.entry_id}
    descriptions = {row.task_sequence for row in rows if row.task_sequence and not row.entry_id}
    context = {}
    if descriptions:
        for sequence, text in db.connection().execute(description_text, {"sequences": list(descriptions)}):
            context[sequence] = source_content(text, 0)
    if entries:
        for key, text, filename, count in db.connection().execute(entry_text, {"entries": list(entries)}):
            context[key] = source_content(text, count + bool(filename))
    return context


def protection(row, user, context):
    if row.archived_at is not None:
        return "任务已归档，请先恢复任务"
    denied = edit_denial(row, user)
    if denied or row.removed_at is not None:
        return denied
    images, has_text, count = context.get(row.entry_id or row.task_sequence, ((), False, 0))
    if not row.legacy and f"task-upload/{row.id}" in images:
        return "正文插图，请在原文中编辑"
    if row.entry_id and count == 1 and not has_text:
        return "这是评论的唯一内容，请在原评论中处理"
    return None


def storage_space(directory):
    # 首次上传前目录尚未创建。已有独立挂载点时以附件目录所在卷为准。
    try:
        try:
            usage = shutil.disk_usage(directory)
        except FileNotFoundError:
            usage = shutil.disk_usage(directory.parent)
    except OSError:
        return None
    return {"total": usage.total, "free": usage.free}


def file_size(directory, row):
    return row.stored_size or disk_size(directory, row.disk_id.hex if row.disk_id else None)


def version(row):
    return f"{row.task_version}/{row.revision}/{row.created_at}/{row.removed_at}"


def describe(row, size, kind, user, reason):
    expires = None
    if row.removed_at is not None:
        expires = row.removed_at + TRASH_TIME
    elif not row.task_id:
        expires = row.created_at + STAGING_TIME
    source = row.kind or ("description" if row.task_id else "staged")
    return dict(id=row.id, filename=row.filename, legacy=row.legacy, version=version(row),
                size=size, kind=kind, uploader=row.uploader, created_at=row.created_at,
                task_id=row.task_id, owner_id=row.owner_id, title=row.title, entry_id=row.entry_id,
                source=source, reason=reason, expires_at=expires, removed_by=row.remover,
                removed_at=row.removed_at, can_purge=row.removed_by == user.id and not reason)


class IndexFile(NamedTuple):
    timestamp: float
    key: str
    legacy: bool
    size: int
    kind: FileKind
    search: str
    uploader_id: int


class FileSet:
    def __init__(self, files):
        self.totals = {}
        for item in files:
            self.totals[item.kind] = self.totals.get(item.kind, 0) + item.size
        files.sort(reverse=True)
        self.recent = files
        self.by_size = None

    def ordered(self, order):
        if order == "recent":
            return self.recent
        if self.by_size is None:
            self.by_size = sorted(self.recent, reverse=True, key=lambda item: (item.size, item.key, item.legacy))
        return self.by_size


class FileSnapshot:
    """每个 SQLite 连接仅保留一个租户的当前快照。只有已发布的可读文件可跨账号复用。"""

    def __init__(self, stamp, modified, sizes):
        self.stamp = stamp
        self.modified = modified
        self.sizes = sizes
        self.published = None
        self.users = {}

    def for_user(self, db, user, now, directory):
        key = user.id, user.role, grants(user).finance
        index = self.users.pop(key, None)
        if index is None or not index.created_at <= now < index.expires_at:
            index = FileIndex(db, user, now, directory, self.sizes)
        if len(self.users) >= 4:
            del self.users[next(iter(self.users))]
        self.users[key] = index
        return index


class FileIndex:
    """报销凭证、草稿、回收站、详情和操作权限均按用户隔离。"""

    def __init__(self, db, user, now, directory, sizes):
        self.created_at = now
        self.user_id = user.id
        self.directory = directory
        self.sizes = sizes
        self.query = file_query(db, user, now)
        f = self.query.selected_columns
        self.detail_query = self.query.where(f.id.in_(bindparam("page_ids", expanding=True)))
        self.details = {}
        self.evidence = {}
        self.views = {}
        self.staged_count, first = db.execute(select(func.count(), func.min(TaskFile.created_at)).where(
            active_file(), TaskFile.uploader_id == user.id, TaskFile.task_sequence.is_(None),
            TaskFile.created_at >= now - STAGING_TIME)).one()
        self.expires_at = first + STAGING_TIME if first is not None else float("inf")
        trash = []
        for row in db.execute(self.query.where(f.removed_at.is_not(None))):
            if edit_denial(row, user):
                continue
            trash.append(self.item(row.id.hex, row.legacy, row.filename, row.removed_at, row.stored_size,
                                   row.id.hex, row.title, row.uploader, row.uploader_id))
            self.expires_at = min(self.expires_at, row.removed_at + TRASH_TIME)
        self.views["trash"] = FileSet(trash)

    def item(self, key, legacy, name, timestamp, stored, disk, title, uploader, uploader_id):
        if not stored and disk and disk not in self.sizes:
            self.sizes[disk] = disk_size(self.directory, disk)
        size = stored or self.sizes.get(disk) or 0
        search = " ".join((name, title or "", uploader)).casefold()
        return IndexFile(timestamp, key, legacy, size, file_kind(name), search, uploader_id)

    def load(self, db, condition):
        f = self.query.selected_columns
        index = self.query.where(f.removed_at.is_(None), condition).with_only_columns(
            f.id.cast(String), f.legacy, f.filename, f.created_at, f.stored_size, f.disk_id.cast(String),
            f.title, f.uploader, f.uploader_id,
        )
        return FileSet([self.item(*row) for row in db.connection().execute(index)])

    def load_expenses(self, db, user):
        files = []
        for row, slot, label, ext, size in evidence_metadata(db, user):
            # 同一单据可有三份凭证。复合编号与任务附件 UUID 分开，不能用于回收操作。
            key = f"expense:{row.id}:{slot}"
            title = re.sub(r'[\\/:*?"<>|]', "_", row.title)[:48]
            name = f"{label}-{title}.{ext}"
            search = f"报销凭证 {row.title} {row.group}"
            if slot == "purchase":
                search += " 购买截图"
            item = self.item(key, False, name, row.created_at, size, None, search, row.name, row.applicant_id)
            files.append(item)
            self.evidence[key] = dict(
                id=key, filename=name, kind=item.kind, size=size, uploader=row.name, created_at=row.created_at,
                source="expense", expense_id=row.id, evidence=slot, title=row.title, version=str(row.version),
                group=row.group, status=row.status,
                reason="报销凭证随原报销单管理，不能单独删除", legacy=False, can_purge=False,
                removed_at=None, removed_by=None, expires_at=None,
            )
        return FileSet(files)

    def files(self, db, snapshot, view, user):
        if view in self.views:
            return self.views[view]
        if view == "expenses":
            self.views[view] = self.load_expenses(db, user)
            return self.views[view]
        f = self.query.selected_columns
        if view == "all":
            if snapshot.published is None:
                snapshot.published = self.load(db, f.task_sequence.is_not(None))
            result = snapshot.published
            expenses = self.files(db, snapshot, "expenses", user)
            drafts = self.files(db, snapshot, "staged", user).recent if self.staged_count else []
            if drafts or expenses.recent:
                result = FileSet(result.recent + drafts + expenses.recent)
        elif view == "staged":
            result = self.load(db, f.task_sequence.is_(None))
        elif "all" in self.views:
            result = FileSet([item for item in self.views["all"].recent if item.uploader_id == self.user_id])
        else:
            result = self.load(db, f.uploader_id == self.user_id)
            expenses = self.files(db, snapshot, "expenses", user)
            mine = [item for item in expenses.recent if item.uploader_id == self.user_id]
            if mine:
                result = FileSet(result.recent + mine)
        self.views[view] = result
        return result

    def describe_page(self, db, user, page):
        # 只保留少量已查看的详情。刷新仍检查本页原件，数据库或目录有变动时重建索引。
        tasks = [item for item in page if item.key not in self.evidence]
        missing = [item for item in tasks if item not in self.details]
        if len(self.details) + len(missing) > 400:
            self.details.clear()
            missing = tasks
        if missing:
            ids = [UUID(item.key) for item in missing]
            rows = db.connection().execute(self.detail_query, {"page_ids": ids}).all()
            context = source_context(db, rows)
            by_id = {(item.key, item.legacy): item for item in missing}
            for row in rows:
                item = by_id.get((row.id.hex, row.legacy))
                if item:
                    name = row.disk_id.hex if row.disk_id and not row.stored_size else None
                    reason = protection(row, user, context)
                    self.details[item] = (name, describe(row, item.size or None, item.kind, user, reason))
        result = []
        changed = False
        for item in page:
            if item.key in self.evidence:
                result.append(self.evidence[item.key])
                continue
            name, detail = self.details[item]
            if name:
                size = disk_size(self.directory, name)
                if size != detail["size"]:
                    self.sizes[name] = size
                    changed = True
                    detail = dict(detail, size=size)
            if detail["size"] is None and not detail["reason"] and detail["removed_at"] is None:
                detail = dict(detail, reason="原件缺失，请联系管理员检查存储")
            result.append(detail)
        return result, changed


def current_snapshot(db, user, directory):
    connection = db.connection()
    # data_version 只可在同一 SQLite 连接上比较。其他连接的提交和本连接的写入分别检测。
    revision = connection.exec_driver_sql("PRAGMA data_version").scalar_one()
    changes = connection.connection.driver_connection.total_changes
    try:
        info = directory.stat()
        modified = info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns
    except FileNotFoundError:
        modified = ()
    except OSError:
        modified = None
    stamp = user.tenant_key, revision, changes
    snapshot = connection.info.get("file_snapshot")
    if snapshot is None or modified is None or modified != snapshot.modified:
        snapshot = FileSnapshot(stamp, modified, {})
    elif stamp != snapshot.stamp:
        # 原件以 UUID 独占写入。仅数据库发生变化时可复用已核实的磁盘大小。
        snapshot = FileSnapshot(stamp, modified, snapshot.sizes)
    connection.info["file_snapshot"] = snapshot
    return snapshot


def filter_files(files, q, kind, order):
    matches = files.ordered(order)
    if kind:
        matches = [item for item in matches if item.kind == kind]
    terms = set(q.casefold().split())
    for term in sorted(terms, key=len, reverse=True):
        matches = [item for item in matches if term in item.search]
    matched_bytes = sum(item.size for item in matches) if kind or terms else sum(files.totals.values())
    return matches, matched_bytes


def list_files(db, user, view, q, kind, order, offset, limit):
    directory = storage_dir(db)
    snapshot = current_snapshot(db, user, directory)
    now = time()
    for _ in range(2):
        index = snapshot.for_user(db, user, now, directory)
        files = index.files(db, snapshot, view, user)
        matches, matched_bytes = filter_files(files, q, kind, order)
        items, changed = index.describe_page(db, user, matches[offset:offset + limit])
        if not changed:
            break
        # 原件被原地改写不会改变目录时间。用本页实测值重新汇总和排序，最多重试一次。
        snapshot.published = None
        snapshot.users.clear()
    trash = index.views["trash"]
    return dict(items=items, count=len(matches), bytes=matched_bytes, totals=files.totals,
                staged_count=index.staged_count, trash_count=len(trash.recent), trash_bytes=sum(trash.totals.values()),
                storage=storage_space(directory))


def restore_file(db, row):
    trash = db.get(FileTrash, row.id)
    item = db.get(TaskFile, row.id)
    if trash.legacy:
        entry = db.get(TaskEntry, row.entry_id)
        if entry.filename:
            raise HTTPException(409, "原评论已有单附件，请刷新后重试。")
        entry.filename = item.filename
        entry.disk_id = None if item.content else item.id
        entry.content = item.content or None
        db.delete(item)
        return
    if row.task_id:
        siblings = db.scalars(select(TaskFile).where(
            active_file(), TaskFile.task_sequence == row.task_sequence, TaskFile.entry_id == row.entry_id,
        ).order_by(TaskFile.position)).all()
        if len(siblings) >= 50:
            raise HTTPException(409, "来源已有 50 个附件，请先移除一个再恢复。")
        # 其他回收中的附件仍占着原来的序号，只给被重新占用的位置腾位。
        position = item.position
        for sibling in siblings:
            if sibling.position == position:
                position += 1
                sibling.position = position
    else:
        item.created_at = time()
    db.delete(trash)


def file_library_router(session, current_user):
    router = APIRouter(prefix="/api/files")

    @router.get("")
    def listing(response: Response, view: View = "all", q: str = Query("", max_length=180),
                kind: FileKind | None = None, order: Literal["recent", "size"] = "recent",
                offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=100),
                user: User = Depends(current_user), db: Session = Depends(session)) -> dict:
        response.headers["Cache-Control"] = "private, no-store"
        db.connection().exec_driver_sql("BEGIN")
        return list_files(db, user, view, q, kind, order, offset, limit)

    @router.post("/{file_id}/{action}", status_code=204)
    def change(file_id: UUID, action: Action, body: FileChange, user: User = Depends(current_user),
               db: Session = Depends(session)):
        row = db.execute(file_query(db, user, time(), file_id, body.legacy)).one_or_none()
        if not row or (row.removed_at is not None and edit_denial(row, user)):
            raise HTTPException(404, "文件不存在或已过期，请刷新列表。")
        if body.version != version(row) or (row.removed_at is None) != (action == "trash"):
            raise HTTPException(409, "文件或来源已更新，请刷新后重新确认。")
        reason = protection(row, user, source_context(db, [row]))
        if reason:
            raise HTTPException(403, reason)
        directory = storage_dir(db)
        if action != "purge" and file_size(directory, row) is None:
            raise HTTPException(409, "原件缺失，请联系管理员检查存储。")
        if action == "purge":
            if row.removed_by != user.id:
                raise HTTPException(403, "仅移除人可以提前彻底删除。")
            db.delete(db.get(TaskFile, row.id))
        else:
            if action == "restore":
                restore_file(db, row)
            elif row.legacy:
                trash_entry_file(db, user, db.get(TaskEntry, row.entry_id))
            else:
                trash_file(db, user, db.get(TaskFile, row.id))
            if row.entry_id:
                db.get(TaskEntry, row.entry_id).revision += 1
            elif row.task_id:
                db.get(Task, row.task_sequence).version += 1
        if action != "trash":
            label = "恢复附件" if action == "restore" else "彻底删除附件"
            audit(db, user, label, f"文件 {file_id}，来源 {row.entry_id or row.task_sequence or '未提交'}")
        removed = [row.id] if action == "purge" and not row.stored_size else []
        if not commit_files(db, removed=removed):
            return Response(status_code=202)

    return router
