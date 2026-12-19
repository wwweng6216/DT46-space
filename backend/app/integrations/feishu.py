import json
from dataclasses import dataclass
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


@dataclass
class FeishuDirectory:
    users: list[FeishuUser]
    departments: dict[str, str]
    members: dict[str, set[str]]
    parents: dict[str, str]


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


def _employee_names(client, ids):
    response = client.post(
        "https://open.feishu.cn/open-apis/directory/v1/employees/mget",
        params={"employee_id_type": "open_id"},
        json={"employee_ids": ids, "required_fields": ["base_info.employee_id", "base_info.name"]},
    )
    names = {}
    for employee in _contact_data(response)["data"]["employees"]:
        base = employee["base_info"]
        name = base["name"]["name"]
        # 通讯录 v3 的 name 只有默认值，中文客户端优先显示多语言姓名。
        chinese = (name.get("i18n_value") or {}).get("zh_cn") or ""
        names[base["employee_id"]] = chinese.strip() or name["default_value"].strip()
    if names.keys() != set(ids):
        raise ValueError("Incomplete employee names")
    return names


def _directory(client, tenant_key):
    params = {"user_id_type": "open_id", "department_id_type": "open_department_id"}
    users, departments = set(), set()
    for page in _pages(client, "scopes", **params):
        users.update(page.get("user_ids") or [])
        departments.update(page.get("department_ids") or [])
    # 批量部门详情可能不返回 parent_department_id，按直属子部门建立关系。
    parents = {}
    pending = list(departments)
    while pending:
        root = pending.pop()
        path = f"departments/{quote(root, safe='')}/children"
        for page in _pages(client, path, fetch_child="false", department_id_type="open_department_id"):
            for item in page.get("items") or []:
                child = item["open_department_id"]
                if child not in departments:
                    pending.append(child)
                    departments.add(child)
                if root != "0":
                    if parents.setdefault(child, root) != root:
                        raise ValueError("Conflicting department parents")
                    ancestor = root
                    while ancestor in parents:
                        if ancestor == child:
                            raise ValueError("Department cycle")
                        ancestor = parents[ancestor]
    members = {}
    for dept in departments:
        members[dept] = set()
        for page in _pages(client, "users/find_by_department", department_id=dept, **params):
            members[dept].update(item["open_id"] for item in page.get("items") or [])
        users.update(members[dept])
    # 根节点代表整个组织，只用于发现成员。
    members.pop("0", None)
    department_names = {}
    for batch in batched(sorted(members), 20):
        response = client.get("https://open.feishu.cn/open-apis/contact/v3/departments/batch",
                              params={**params, "department_ids": list(batch)})
        for item in _contact_data(response)["data"]["items"]:
            department_names[item["open_department_id"]] = item["name"].strip()
    if department_names.keys() != members.keys() or not all(department_names.values()):
        raise ValueError("Incomplete department list")
    profiles = []
    for batch in batched(sorted(users), 50):
        response = client.get("https://open.feishu.cn/open-apis/contact/v3/users/batch",
                              params={**params, "user_ids": list(batch)})
        items = _contact_data(response)["data"]["items"]
        if {item["open_id"] for item in items} != set(batch):
            raise ValueError("Incomplete member list")
        people = [item for item in items if not item.get("is_agent")]
        if not people:
            continue
        names = _employee_names(client, [item["open_id"] for item in people])
        for item in people:
            profiles.append(FeishuUser(
                tenant_key=tenant_key, open_id=item["open_id"], name=names[item["open_id"]],
                avatar_url=(item.get("avatar") or {}).get("avatar_72") or "",
            ))
    return FeishuDirectory(profiles, department_names, members, parents)


def authorize_app(client, settings: Settings):
    response = client.post(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"app_id": settings.FEISHU_APP_ID, "app_secret": settings.FEISHU_APP_SECRET},
    )
    token = _contact_data(response)["tenant_access_token"]
    client.headers["Authorization"] = f"Bearer {token}"


def task_action_card(settings, *, title, due, task_key, heading, notice_id, version, stage):
    def plain(text):
        return {"tag": "plain_text", "content": text}

    def button(kind, label):
        value = {"notice_id": str(notice_id), "version": version, "kind": kind}
        return {
            "tag": "button", "text": plain(label),
            "behaviors": [{"type": "callback", "value": value}],
        }

    url = urljoin(settings.FEISHU_REDIRECT_URI, "/tasks?task=" + task_key)
    elements = [{"tag": "div", "text": plain(f"{title}\n截止日期　{due}")}]
    if stage == "todo":
        elements.append(button("start", "接单并开始"))
    if stage in ("todo", "doing"):
        elements.append({
            "tag": "form", "name": "delivery", "elements": [
                {"tag": "input", "name": "text", "required": True, "input_type": "multiline_text",
                 "placeholder": plain("填写进度、成果说明或链接"), "width": "fill", "max_length": 1000},
                {**button("comment", "更新进度"), "name": "progress", "form_action_type": "submit"},
                {**button("submit", "提交验收"), "name": "submit", "form_action_type": "submit", "type": "primary"},
            ],
        })
        elements.append({"tag": "button", "text": plain("添加附件"),
                         "behaviors": [{"type": "open_url", "default_url": url + "&action=submit"}]})
    elements.append({"tag": "button", "text": plain("查看任务"),
                     "behaviors": [{"type": "open_url", "default_url": url}]})
    return {
        "schema": "2.0", "config": {"enable_forward": False},
        "header": {"template": "blue", "title": plain(heading)}, "body": {"elements": elements},
    }


def send_task_card(client, settings, *, recipient, title, due, task_key, heading, message_uuid,
                   version=None, stage=None):
    if settings.card_actions_enabled and version is not None and stage is not None:
        card = task_action_card(settings, title=title, due=due, task_key=task_key, heading=heading,
                                notice_id=message_uuid, version=version, stage=stage)
        return _post_card(client, recipient, card, message_uuid)
    url = urljoin(settings.FEISHU_REDIRECT_URI, "/tasks?task=" + task_key)
    return send_card(client, recipient, heading, f"{title}\n截止日期　{due}", url, "查看任务", message_uuid)


def send_expense_card(client, settings, *, recipient, heading, expense_id, message_uuid):
    url = urljoin(settings.FEISHU_REDIRECT_URI, "/expenses?expense=" + str(expense_id))
    return send_card(client, recipient, heading, "请前往 DT46 Space 查看报销详情。", url, "查看报销单", message_uuid)


def send_card(client, recipient, heading, text, url, button, message_uuid):
    card = {
        "header": {"template": "blue", "title": {"tag": "plain_text", "content": heading}},
        "elements": [
            {"tag": "div", "text": {"tag": "plain_text", "content": text}},
            {"tag": "action", "actions": [{
                "tag": "button", "type": "primary", "url": url,
                "text": {"tag": "plain_text", "content": button},
            }]},
        ],
    }
    return _post_card(client, recipient, card, message_uuid)


def _post_card(client, recipient, card, message_uuid):
    response = client.post(
        "https://open.feishu.cn/open-apis/im/v1/messages",
        params={"receive_id_type": "open_id"},
        json={"receive_id": recipient, "msg_type": "interactive",
              "content": json.dumps(card, ensure_ascii=False), "uuid": str(message_uuid)},
    )
    response.raise_for_status()
    result = response.json()
    if result["code"] != 0 or not result["data"]["message_id"]:
        raise ValueError("Feishu rejected the card")
    return result["data"]["message_id"]


def fetch_directory(settings: Settings) -> FeishuDirectory:
    try:
        with httpx2.Client(timeout=8) as client:
            authorize_app(client, settings)
            return _directory(client, settings.FEISHU_TENANT_KEY)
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
