import json
from itertools import batched
from urllib.parse import quote, urljoin

import httpx2
from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.core.config import Settings


class FeishuUser(BaseModel):
    tenant_key: str = Field(min_length=1)
    open_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    avatar_url: str = ""


def _contact_data(response):
    response.raise_for_status()
    payload = response.json()
    if payload["code"] != 0:
        raise ValueError("Feishu contact request failed")
    return payload


def _pages(client, path, **params):
    seen = set()
    while True:
        response = client.get("https://open.feishu.cn/open-apis/contact/v3/" + path, params=params)
        page = _contact_data(response)["data"]
        yield page
        if not page.get("has_more"):
            return
        token = page["page_token"]
        if not token or token in seen:
            raise ValueError("Invalid page token")
        seen.add(token)
        params["page_token"] = token


def _visible_users(client):
    params = {"user_id_type": "open_id", "department_id_type": "open_department_id"}
    users, departments = set(), set()
    for page in _pages(client, "scopes", **params):
        users.update(page.get("user_ids") or [])
        departments.update(page.get("department_ids") or [])
    for root in list(departments):
        path = f"departments/{quote(root, safe='')}/children"
        for page in _pages(client, path, fetch_child="true", department_id_type="open_department_id"):
            departments.update(item["open_department_id"] for item in page.get("items") or [])
    for dept in departments:
        for page in _pages(client, "users/find_by_department", department_id=dept, **params):
            users.update(item["open_id"] for item in page.get("items") or [])
    for batch in batched(sorted(users), 50):
        response = client.get("https://open.feishu.cn/open-apis/contact/v3/users/batch",
                              params={**params, "user_ids": list(batch)})
        items = _contact_data(response)["data"]["items"]
        if {item["open_id"] for item in items} != set(batch):
            raise ValueError("Incomplete member list")
        yield from items


def authorize_app(client, settings: Settings):
    response = client.post(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"app_id": settings.FEISHU_APP_ID, "app_secret": settings.FEISHU_APP_SECRET},
    )
    token = _contact_data(response)["tenant_access_token"]
    client.headers["Authorization"] = f"Bearer {token}"


def send_task_card(client, settings, *, recipient, title, due, task_key, heading, message_uuid):
    url = urljoin(settings.FEISHU_REDIRECT_URI, "/tasks?task=" + task_key)
    card = {
        "header": {"template": "blue", "title": {"tag": "plain_text", "content": heading}},
        "elements": [
            {"tag": "div", "text": {"tag": "plain_text", "content": f"{title}\n截止日期　{due}"}},
            {"tag": "action", "actions": [{
                "tag": "button", "type": "primary", "url": url,
                "text": {"tag": "plain_text", "content": "查看任务"},
            }]},
        ],
    }
    response = client.post(
        "https://open.feishu.cn/open-apis/im/v1/messages",
        params={"receive_id_type": "open_id"},
        json={"receive_id": recipient, "msg_type": "interactive",
              "content": json.dumps(card, ensure_ascii=False), "uuid": str(message_uuid)},
    )
    response.raise_for_status()
    result = response.json()
    if result["code"] != 0 or not result["data"]["message_id"]:
        raise ValueError("Feishu rejected the task card")
    return result["data"]["message_id"]


def fetch_members(settings: Settings) -> list[FeishuUser]:
    try:
        with httpx2.Client(timeout=8) as client:
            authorize_app(client, settings)
            return [
                FeishuUser(
                    tenant_key=settings.FEISHU_TENANT_KEY, open_id=item["open_id"], name=item["name"],
                    avatar_url=(item.get("avatar") or {}).get("avatar_72") or "",
                )
                for item in _visible_users(client) if not item.get("is_agent")
            ]
    except (httpx2.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(502, "飞书同步失败，请检查通讯录权限和应用可用范围后重试。") from exc


def exchange_code(settings: Settings, code: str) -> FeishuUser:
    if not all((settings.FEISHU_APP_ID, settings.FEISHU_APP_SECRET, settings.FEISHU_TENANT_KEY)):
        raise HTTPException(503, "飞书登录尚未配置")

    try:
        with httpx2.Client(timeout=8) as client:
            token = client.post(
                "https://accounts.feishu.cn/oauth/v3/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": settings.FEISHU_APP_ID,
                    "client_secret": settings.FEISHU_APP_SECRET,
                    "redirect_uri": settings.FEISHU_REDIRECT_URI,
                    "code": code,
                },
            )
            if token.status_code == 400 or (
                token.is_success and not token.json().get("access_token")
            ):
                raise HTTPException(401, "飞书授权失败，请重新登录")
            token.raise_for_status()
            response = client.get(
                "https://open.feishu.cn/open-apis/authen/v1/user_info",
                headers={"Authorization": f"Bearer {token.json()['access_token']}"},
            )
            response.raise_for_status()
            payload = response.json()
            if payload["code"] != 0:
                raise HTTPException(502, "飞书未返回有效用户信息")
            user = FeishuUser.model_validate(payload["data"])
    except (httpx2.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(502, "飞书登录服务暂不可用") from exc

    if user.tenant_key != settings.FEISHU_TENANT_KEY:
        raise HTTPException(403, "该飞书账号不属于本团队")
    return user
