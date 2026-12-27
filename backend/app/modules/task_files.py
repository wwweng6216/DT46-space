import logging
import re
from itertools import batched
from os import stat
from pathlib import Path
from shutil import copyfileobj
from stat import S_ISREG
from time import time
from urllib.parse import quote
from uuid import UUID, uuid4

import jwt
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import ForeignKey, delete, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.config import BACKEND_DIR
from app.core.database import Base
from app.modules.users.access import audit
from app.modules.users.models import User
from app.modules.video_preview import prepare_preview

MAX_FILE = 200 * 1024 * 1024
STAGING_TIME = 24 * 60 * 60
TRASH_TIME = 7 * STAGING_TIME
DISK_SUFFIXES = ("", ".mp4", ".failed", ".part.mp4")


class TaskFile(Base):
    __tablename__ = "task_files"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    uploader_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[float] = mapped_column(default=time)
    task_sequence: Mapped[int | None] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), index=True)
    entry_id: Mapped[UUID | None] = mapped_column(ForeignKey("task_entries.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(default=0)
    filename: Mapped[str]
    content: Mapped[bytes] = mapped_column(deferred=True)


class FileTrash(Base):
    __tablename__ = "file_trash"

    file_id: Mapped[UUID] = mapped_column(ForeignKey("task_files.id", ondelete="CASCADE"), primary_key=True)
    removed_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    removed_at: Mapped[float] = mapped_column(default=time, index=True)
    legacy: Mapped[bool] = mapped_column(default=False)


def active_file():
    return TaskFile.id.not_in(select(FileTrash.file_id))


def trash_file(db, user, item, *, legacy=False):
    db.add(FileTrash(file_id=item.id, removed_by=user.id, legacy=legacy))
    source = item.entry_id or item.task_sequence or "未提交"
    audit(db, user, "移入文件回收站", f"文件 {item.id}，来源 {source}")


def trash_entry_file(db, user, entry):
    # 单附件移入原件表时复用磁盘编号，备份和定时清理仍能找到它。
    item = TaskFile(id=entry.disk_id or uuid4(), task_sequence=entry.task_sequence, entry_id=entry.id,
                    uploader_id=entry.author_id, created_at=entry.created_at,
                    filename=entry.filename, content=entry.content or b"")
    entry.filename = entry.disk_id = entry.content = None
    db.add(item)
    db.flush()
    trash_file(db, user, item, legacy=True)


class FileView(BaseModel):
    id: UUID
    filename: str


VIDEO_TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm",
               ".mov": "video/quicktime", ".ogv": "video/ogg"}


def storage_dir(db):
    database = db.get_bind().url.database
    if not database or database == ":memory:":
        return BACKEND_DIR / "uploads" / "memory"
    path = Path(database)
    return path.with_name(path.name + ".files")


def disk_size(directory, name):
    if name:
        try:
            meta = stat(f"{directory}/{name}")
            if S_ISREG(meta.st_mode) and meta.st_size:
                return meta.st_size
        except OSError:
            pass
    return None


def original_path(db, file_id):
    directory = storage_dir(db)
    if disk_size(directory, file_id.hex) is None:
        raise HTTPException(404, "原件缺失，请联系管理员检查存储。")
    return directory / file_id.hex


def attachment_name(file):
    if not file:
        return None
    filename = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
    if file.size is None or file.size > MAX_FILE:
        raise HTTPException(413, "单个附件不能超过 200 MB。")
    if not file.size or not filename or len(filename) > 180 or not filename.isprintable():
        raise HTTPException(422, "请检查文件名和文件内容。")
    return filename


def save_file(db, file, file_id):
    # FastAPI has already spooled large multipart parts to a temporary file.
    directory = storage_dir(db)
    path = directory / file_id.hex
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.open("xb") as output:
            try:
                copyfileobj(file.file, output, length=1024 * 1024)
                output.flush()
            except OSError:
                path.unlink(missing_ok=True)
                raise
    except OSError as exc:
        raise HTTPException(507, "附件保存失败，请检查服务器存储空间。") from exc


def same_attachment(db, previous, file):
    if not file:
        return previous.filename is None
    if previous.disk_id is None:
        return previous.content == file.file.read(len(previous.content or b"") + 1)
    with (storage_dir(db) / previous.disk_id.hex).open("rb") as stored:
        while chunk := stored.read(1024 * 1024):
            if file.file.read(len(chunk)) != chunk:
                return False
        return not file.file.read(1)


def expire_drafts(db):
    expired = delete(TaskFile).where(active_file(), TaskFile.task_sequence.is_(None),
                                     TaskFile.created_at < time() - STAGING_TIME)
    return set(db.scalars(expired.returning(TaskFile.id)))


def remove_path(path):
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError:
        logging.exception("附件清理失败，等待下次清理 %s", path.name)
        return False


def remove_disk_file(directory, file_id):
    success = True
    for suffix in DISK_SUFFIXES:
        if not remove_path(directory / (file_id.hex + suffix)):
            success = False
    return success


def source_disk_ids(db, sequence, entry_id=None):
    """在级联删除前收集原件，包括此来源仍在回收站的文件。"""
    from app.modules.tasks import TaskEntry

    files = select(TaskFile.id).where(TaskFile.task_sequence == sequence, func.length(TaskFile.content) == 0)
    singles = select(TaskEntry.disk_id).where(TaskEntry.task_sequence == sequence, TaskEntry.disk_id.is_not(None))
    if entry_id is not None:
        files = files.where(TaskFile.entry_id == entry_id)
        singles = singles.where(TaskEntry.id == entry_id)
    return set(db.scalars(files.union_all(singles)))


def referenced_ids(db, candidates=None):
    from app.modules.tasks import TaskEntry

    files = select(TaskFile.id)
    singles = select(TaskEntry.disk_id).where(TaskEntry.disk_id.is_not(None))
    if candidates is not None:
        files = files.where(TaskFile.id.in_(candidates))
        singles = singles.where(TaskEntry.disk_id.in_(candidates))
    return set(db.scalars(files.union_all(singles)))


def commit_files(db, *, removed=(), upload: tuple[UploadFile, UUID] | None = None):
    """先完成校验和级联操作。新文件在提交前写入，旧文件只在提交成功后清理。"""
    directory = storage_dir(db)
    db.flush()
    pending = set()
    for batch in batched(removed, 400):
        pending.update(set(batch) - referenced_ids(db, batch))
    if upload:
        save_file(db, *upload)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        # 提交结果有疑问时重新核对，数据库不可用时由定时清理处理遗留文件。
        if upload:
            _, upload_id = upload
            if not referenced_ids(db, [upload_id]):
                remove_disk_file(directory, upload_id)
        raise
    success = True
    for file_id in pending:
        if not remove_disk_file(directory, file_id):
            success = False
    return success


def clean_files(engine):
    with Session(engine) as db:
        directory = storage_dir(db)
        purged = expire_drafts(db)
        expired = select(FileTrash.file_id).where(FileTrash.removed_at <= time() - TRASH_TIME)
        purged.update(db.scalars(delete(TaskFile).where(TaskFile.id.in_(expired)).returning(TaskFile.id)))
        db.commit()
        if not directory.is_dir():
            return
        # 到期的草稿和回收记录可以整组清理。孤儿文件按各自的修改时间判断。
        cutoff = time() - STAGING_TIME
        orphans = []
        for path in directory.iterdir():
            if path.name[32:] not in DISK_SUFFIXES or not re.fullmatch("[0-9a-f]{32}", path.name[:32]):
                continue
            file_id = UUID(path.name[:32])
            try:
                if file_id not in purged and path.stat().st_mtime < cutoff:
                    orphans.append((file_id, path))
            except OSError:
                continue
        # 单附件可在两张表间移动，必须用同一份数据库快照核对。
        live = referenced_ids(db)
        for file_id in purged - live:
            remove_disk_file(directory, file_id)
        for file_id, path in orphans:
            if file_id not in live:
                remove_path(path)


def disk_response(db, file_id, filename, media_type=None):
    path = original_path(db, file_id)
    if media_type and disk_size(path.parent, file_id.hex + ".mp4"):
        path = path.with_suffix(".mp4")
        filename = Path(filename).stem + ".mp4"
        media_type = "video/mp4"
    db.close()
    return FileResponse(path, filename=filename, media_type=media_type or "application/octet-stream",
                        content_disposition_type="inline" if media_type else "attachment",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
                                 "Content-Security-Policy": "sandbox"})


def download_response(filename, content):
    return Response(content, media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
    })


def attach_files(db, user, sequence, ids, entry_id=None):
    """Replace one description or entry's attachments in the caller's transaction."""
    if len(ids) != len(set(ids)):
        raise HTTPException(422, "附件重复。")
    existing = (TaskFile.task_sequence == sequence) & (TaskFile.entry_id == entry_id)
    staged = (TaskFile.task_sequence.is_(None) & (TaskFile.uploader_id == user.id)
              & (TaskFile.created_at >= time() - STAGING_TIME))
    rows = db.scalars(select(TaskFile).where(active_file(), or_(existing, staged & TaskFile.id.in_(ids))))
    files = {item.id: item for item in rows}
    if set(ids) - files.keys():
        raise HTTPException(422, "附件无效或已过期，请重新上传。")
    for position, file_id in enumerate(ids):
        item = files.pop(file_id)
        item.task_sequence = sequence
        item.entry_id = entry_id
        item.position = position
    for removed in files.values():
        trash_file(db, user, removed)


def files_for(db, sequence, entry_id=None) -> list[FileView]:
    query = select(TaskFile.id, TaskFile.filename).where(
        active_file(), TaskFile.task_sequence == sequence, TaskFile.entry_id == entry_id,
    ).order_by(TaskFile.position)
    return [FileView(id=file_id, filename=name) for file_id, name in db.execute(query)]


def task_file_router(session, current_user, entries_for):
    from app.modules.tasks import Task, TaskEntry

    router = APIRouter(prefix="/uploads")

    @router.post("", response_model=FileView, status_code=201)
    def upload(file: UploadFile, user: User = Depends(current_user), db: Session = Depends(session)):
        filename = attachment_name(file)
        expired = expire_drafts(db)
        # Empty content marks an external file. Older rows contain nonempty bytes.
        item = TaskFile(id=uuid4(), uploader_id=user.id, filename=filename, content=b"")
        db.add(item)
        result = FileView(id=item.id, filename=item.filename)
        commit_files(db, removed=expired, upload=(file, item.id))
        return result

    def visible_file(db, user, file_id):
        row = db.execute(select(TaskFile, func.length(TaskFile.content)).where(
            TaskFile.id == file_id, active_file())).one_or_none()
        missing = HTTPException(404, "附件不存在或已撤回")
        if not row:
            raise missing
        item, stored_size = row
        if item.task_sequence is None:
            if item.uploader_id != user.id or item.created_at < time() - STAGING_TIME:
                raise missing
        else:
            task = db.get(Task, item.task_sequence)
            if not task:
                raise missing
            entries = entries_for(db, user, task.owner_id, task.id)
            if item.entry_id:
                entry = entries.with_only_columns(TaskEntry.id).where(TaskEntry.id == item.entry_id)
                if not db.scalar(entry):
                    raise missing
        return item, stored_size

    @router.get("/{file_id}")
    def download(file_id: UUID, user: User = Depends(current_user), db: Session = Depends(session)):
        item, stored_size = visible_file(db, user, file_id)
        if stored_size:
            return download_response(item.filename, item.content)
        return disk_response(db, item.id, item.filename)

    @router.get("/{file_id}/access")
    def access(file_id: UUID, request: Request, background: BackgroundTasks, play: bool = False,
               convert: bool = False, user: User = Depends(current_user), db: Session = Depends(session)):
        item, stored_size = visible_file(db, user, file_id)
        suffix = Path(item.filename).suffix.lower()
        source = None if stored_size else original_path(db, file_id)
        if play and suffix in VIDEO_TYPES and source:
            # MOV 即使使用 H.264，也可能包含浏览器无法播放的 PCM 音轨。
            if not prepare_preview(source, background, force=convert or suffix == ".mov"):
                db.close()
                return Response(status_code=202, headers={"Cache-Control": "no-store"})
        settings = request.app.state.settings
        # Native video and download requests cannot set the API's Authorization header.
        token = jwt.encode({"aud": "task-file:" + file_id.hex, "sub": str(user.id), "exp": int(time()) + 3600},
                           settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
        response = Response(status_code=204, headers={"Cache-Control": "no-store"})
        response.set_cookie("task_media", token, max_age=3600, httponly=True, samesite="strict",
                            secure=settings.APP_ENV != "dev", path=f"/api/tasks/uploads/{file_id}/media")
        return response

    @router.get("/{file_id}/media")
    def media(file_id: UUID, request: Request, play: bool = False, db: Session = Depends(session)):
        settings = request.app.state.settings
        try:
            claims = jwt.decode(request.cookies.get("task_media", ""), settings.JWT_SECRET_KEY,
                                algorithms=[settings.JWT_ALGORITHM], audience="task-file:" + file_id.hex,
                                options={"require": ["exp", "sub", "aud"]})
        except jwt.InvalidTokenError as exc:
            raise HTTPException(401, "附件访问已过期，请重新打开。") from exc
        user = db.get(User, int(claims["sub"]))
        if not user or not user.active or user.tenant_key != settings.FEISHU_TENANT_KEY:
            raise HTTPException(403, "此账号无访问权限")
        item, stored_size = visible_file(db, user, file_id)
        media_type = VIDEO_TYPES.get(Path(item.filename).suffix.lower()) if play else None
        if stored_size:
            if media_type:
                return Response(item.content, media_type=media_type, headers={
                    "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "sandbox"})
            return download_response(item.filename, item.content)
        return disk_response(db, item.id, item.filename, media_type)

    return router
