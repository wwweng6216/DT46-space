from pathlib import Path
from shutil import copyfileobj
from time import time
from urllib.parse import quote
from uuid import UUID, uuid4

import jwt
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import ForeignKey, delete, or_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.config import BACKEND_DIR
from app.core.database import Base
from app.modules.users.models import User
from app.modules.video_preview import prepare_preview

MAX_FILE = 200 * 1024 * 1024
STAGING_TIME = 24 * 60 * 60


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


def clean_files(engine):
    from app.modules.tasks import TaskEntry

    with Session(engine) as db:
        directory = storage_dir(db)
        db.execute(delete(TaskFile).where(TaskFile.task_sequence.is_(None),
                                          TaskFile.created_at < time() - STAGING_TIME))
        db.commit()
        # Snapshot candidates first. Recent writes and unfinished transactions get a grace period.
        cutoff = time() - STAGING_TIME
        candidates = [path for path in directory.glob("[0-9a-f]" * 32) if path.stat().st_mtime < cutoff]
        live = set(db.scalars(select(TaskFile.id)))
        live.update(db.scalars(select(TaskEntry.disk_id).where(TaskEntry.disk_id.is_not(None))))
        for cached in directory.glob("[0-9a-f]" * 32 + ".*"):
            if UUID(cached.name.split(".")[0]) not in live and cached.stat().st_mtime < cutoff:
                cached.unlink(missing_ok=True)
        for path in candidates:
            if UUID(path.name) not in live:
                path.unlink(missing_ok=True)


def disk_response(db, file_id, filename, media_type=None):
    path = storage_dir(db) / file_id.hex
    if media_type and path.with_suffix(".mp4").is_file():
        path = path.with_suffix(".mp4")
        filename = Path(filename).stem + ".mp4"
        media_type = "video/mp4"
    if not path.is_file():
        raise HTTPException(404, "附件不存在或已撤回")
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
    rows = db.scalars(select(TaskFile).where(or_(existing, staged & TaskFile.id.in_(ids))))
    files = {item.id: item for item in rows}
    if set(ids) - files.keys():
        raise HTTPException(422, "附件无效或已过期，请重新上传。")
    for position, file_id in enumerate(ids):
        item = files.pop(file_id)
        item.task_sequence = sequence
        item.entry_id = entry_id
        item.position = position
    for removed in files.values():
        db.delete(removed)


def files_for(db, sequence, entry_id=None) -> list[FileView]:
    query = select(TaskFile.id, TaskFile.filename).where(
        TaskFile.task_sequence == sequence, TaskFile.entry_id == entry_id,
    ).order_by(TaskFile.position)
    return [FileView(id=file_id, filename=name) for file_id, name in db.execute(query)]


def task_file_router(session, current_user, entries_for):
    from app.modules.tasks import Task, TaskEntry

    router = APIRouter(prefix="/uploads")

    @router.post("", response_model=FileView, status_code=201)
    def upload(file: UploadFile, user: User = Depends(current_user), db: Session = Depends(session)):
        filename = attachment_name(file)
        db.execute(delete(TaskFile).where(TaskFile.task_sequence.is_(None),
                                          TaskFile.created_at < time() - STAGING_TIME))
        # Empty content marks an external file. Older rows contain nonempty bytes.
        item = TaskFile(id=uuid4(), uploader_id=user.id, filename=filename, content=b"")
        save_file(db, file, item.id)
        db.add(item)
        db.flush()
        result = FileView(id=item.id, filename=item.filename)
        db.commit()
        return result

    def visible_file(db, user, file_id):
        item = db.get(TaskFile, file_id)
        missing = HTTPException(404, "附件不存在或已撤回")
        if not item:
            raise missing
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
        return item

    @router.get("/{file_id}")
    def download(file_id: UUID, user: User = Depends(current_user), db: Session = Depends(session)):
        item = visible_file(db, user, file_id)
        if item.content:
            return download_response(item.filename, item.content)
        return disk_response(db, item.id, item.filename)

    @router.get("/{file_id}/access")
    def access(file_id: UUID, request: Request, background: BackgroundTasks, play: bool = False,
               convert: bool = False, user: User = Depends(current_user), db: Session = Depends(session)):
        item = visible_file(db, user, file_id)
        suffix = Path(item.filename).suffix.lower()
        if play and suffix in VIDEO_TYPES and not item.content:
            source = storage_dir(db) / file_id.hex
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
        item = visible_file(db, user, file_id)
        media_type = VIDEO_TYPES.get(Path(item.filename).suffix.lower()) if play else None
        if item.content:
            if media_type:
                return Response(item.content, media_type=media_type, headers={
                    "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "sandbox"})
            return download_response(item.filename, item.content)
        return disk_response(db, item.id, item.filename, media_type)

    return router
