import asyncio
import json
import sqlite3
from base64 import b64decode
from hashlib import sha256
from hmac import compare_digest
from time import time
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AliasPath, BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.integrations.feishu import task_action_card
from app.modules.collaboration import post_entry
from app.modules.tasks import Assignment, Task, TaskNotice
from app.modules.users.models import DirectoryMember, User


class CardValue(BaseModel):
    notice_id: UUID
    version: int = Field(strict=True, ge=1)
    kind: Literal["start", "comment", "submit"]


class CardAction(BaseModel):
    tag: Literal["button"]
    value: CardValue
    form_value: dict[str, str] | None = None


class CardCallback(BaseModel):
    schema_version: Literal["2.0"] = Field(alias="schema")
    event_type: Literal["card.action.trigger"] = Field(validation_alias=AliasPath("header", "event_type"))
    event_id: str = Field(validation_alias=AliasPath("header", "event_id"), min_length=1)
    app_id: str = Field(validation_alias=AliasPath("header", "app_id"))
    tenant_key: str = Field(validation_alias=AliasPath("header", "tenant_key"))
    token: str = Field(validation_alias=AliasPath("header", "token"), repr=False)
    operator_tenant: str = Field(validation_alias=AliasPath("event", "operator", "tenant_key"))
    open_id: str = Field(validation_alias=AliasPath("event", "operator", "open_id"), min_length=1)
    action: CardAction = Field(validation_alias=AliasPath("event", "action"))


def decrypt_callback(encrypted: str, key: str) -> bytes:
    data = b64decode(encrypted, validate=True)
    cipher = Cipher(algorithms.AES(sha256(key.encode()).digest()), modes.CBC(data[:16]))
    decryptor = cipher.decryptor()
    padded = decryptor.update(data[16:]) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


def verify_callback(body, headers, settings):
    key = settings.FEISHU_ENCRYPT_KEY
    token = settings.FEISHU_VERIFICATION_TOKEN.encode()
    signature = headers.get("X-Lark-Signature")
    if signature:
        timestamp = headers["X-Lark-Request-Timestamp"]
        nonce = headers["X-Lark-Request-Nonce"]
        if not nonce or len(timestamp) != 10 or not timestamp.isdigit() or abs(time() - int(timestamp)) > 300:
            raise ValueError
        expected = sha256((timestamp + nonce + key).encode() + body).hexdigest()
        if not compare_digest(signature, expected):
            raise ValueError

    payload = json.loads(decrypt_callback(json.loads(body)["encrypt"], key))
    # 飞书校验回调地址时可以没有签名，仅回显已解密并通过 token 校验的 challenge。
    if payload.get("type") == "url_verification":
        challenge = payload["challenge"]
        if not isinstance(challenge, str) or not challenge or not compare_digest(payload["token"].encode(), token):
            raise ValueError
        return challenge
    if not signature:
        raise ValueError
    callback = CardCallback.model_validate(payload)
    if not (compare_digest(callback.token.encode(), token) and callback.app_id == settings.FEISHU_APP_ID
            and callback.tenant_key == callback.operator_tenant == settings.FEISHU_TENANT_KEY):
        raise ValueError
    return callback


def begin_card_write(db):
    # 目录同步和定时任务也可能持有 SQLite 写锁。只在等待本次事务时缩短连接的超时。
    connection = db.connection()
    previous = connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
    connection.exec_driver_sql("PRAGMA busy_timeout=500")
    try:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    except OperationalError as exc:
        if exc.orig.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        raise HTTPException(503, "系统繁忙，请重试。") from exc
    finally:
        connection.exec_driver_sql(f"PRAGMA busy_timeout={previous}")


def handle_action(db, settings, callback):
    from app.modules.task_migration import migrated_children

    action = callback.action
    value = action.value
    # 与网页写请求一样，在读取成员状态、当前派发和版本之前取得写锁。
    begin_card_write(db)
    row = db.execute(
        select(User, Task.owner_id, Task.id)
        .join(DirectoryMember, DirectoryMember.user_id == User.id)
        .join(TaskNotice, TaskNotice.assignee_id == User.id)
        .join(Task, Task.sequence == TaskNotice.task_sequence)
        .join(Assignment, Assignment.task_sequence == Task.sequence)
        .where(TaskNotice.id == value.notice_id, Assignment.assignee_id == User.id,
               Task.sequence.not_in(migrated_children()),
               User.tenant_key == callback.tenant_key, User.open_id == callback.open_id, User.active)
    ).one_or_none()
    if not row:
        raise HTTPException(403, "任务已撤回或你已无权操作。")
    user, owner_id, task_id = row
    sender = "me" if owner_id == user.id else owner_id
    text = "" if value.kind == "start" else (action.form_value or {}).get("text", "")
    if len(text) > 1000:
        raise HTTPException(422, "卡片最多可填写 1000 个字。")
    request_id = uuid5(NAMESPACE_URL, f"feishu:{callback.app_id}:{callback.event_id}")
    result = post_entry(db, user, owner_id, task_id, kind=value.kind, version=value.version,
                        request_id=request_id, text=text)
    heading = {"todo": "待开始", "doing": "进行中", "review": "等待验收", "done": "已完成"}
    card = task_action_card(settings, title=result.title, due=result.due, task_key=f"{sender}/{task_id}",
                            heading=heading[result.stage], notice_id=value.notice_id,
                            version=result.version, stage=result.stage)
    return {"toast": {"type": "success", "content": "已保存"}, "card": {"type": "raw", "data": card}}


def card_router(session, settings):
    router = APIRouter(prefix="/api/feishu")

    async def verified(request: Request):
        if not settings.card_actions_enabled:
            raise HTTPException(404, "卡片交互未启用")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 65536:
                raise HTTPException(413, "回调数据过大")
            body.extend(chunk)
        try:
            event = verify_callback(bytes(body), request.headers, settings)
        except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
            raise HTTPException(403, "飞书回调验证失败") from None
        if isinstance(event, str):
            yield event
            return
        # 网址校验须在 1 秒内响应，业务回调共 3 秒，先验签再限时排队。
        writer = request.app.state.writer
        try:
            await asyncio.wait_for(writer.acquire(), timeout=1.5)
        except TimeoutError:
            yield None
            return
        try:
            yield event
        finally:
            writer.release()

    @router.post("/cards")
    def callback(event=Depends(verified), db: Session = Depends(session)):
        if isinstance(event, str):
            return {"challenge": event}
        if event is None:
            return {"toast": {"type": "error", "content": "系统繁忙，请重试。"}}
        try:
            return handle_action(db, settings, event)
        except HTTPException as exc:
            # 通过飞书校验的请求用 toast 报告业务错误，保留输入内容。
            return {"toast": {"type": "error", "content": exc.detail}}

    return router
