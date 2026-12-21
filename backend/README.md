# DT46-space 后端

在 `backend/` 目录使用 uv 和 Python 3.14 启动本地服务。

```bash
uv sync --locked
uv run --locked python main.py
```

访问 [接口文档](http://127.0.0.1:8000/docs) 或 [健康检查](http://127.0.0.1:8000/api/health)。
服务监听本机 8000 端口，启动时自动创建 SQLite 数据库 `data/team_space.db` 和用户表，启用 WAL。

## 登录配置

在 `backend/.env` 填写配置，首次创建可复制 `.env.example`。设置 `JWT_SECRET_KEY` 后登录凭证可跨重启使用。
开发环境留空时每次启动生成临时密钥。生产环境用 `APP_ENV=prod`，必须设置至少 32 字符的随机密钥，可用 `openssl rand -hex 32` 生成。

1. 填写 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 和战队组织的 `FEISHU_TENANT_KEY`，将应用可用范围限定到战队成员。
2. 将 `FEISHU_REDIRECT_URI` 设为前端回调地址，在飞书后台登记相同地址，重启后端。
3. 前端回调校验 OAuth state 后，向 `POST /api/auth/feishu` 提交 JSON `{"code":"授权码"}`。后端核验组织并创建或更新成员，返回本地登录令牌。
4. 使用 `Authorization: Bearer <access_token>` 请求 `GET /api/users/me`。禁用成员时设置其 `users.active=0`，已有令牌也会被拒绝。

飞书未配置时登录返回 503。开发环境可用以下命令在临时数据库中测试登录和鉴权，测试使用模拟飞书响应。

```bash
uv run --locked python -m unittest discover -s tests -v
```

## 飞书通讯录同步

应用身份需要通讯录基本信息、用户基本信息、部门基础信息权限，以及 `directory:employee:read` 和 `directory:employee.base.name.name:read`。员工数据范围需覆盖通讯录可见成员。队长可在「战队成员」点击「同步飞书成员」。在 Compose 项目根目录的 `.env` 设置 `FEISHU_DIRECTORY_SYNC_MINUTES=15` 后运行 `docker compose up -d`，服务启动时和每 15 分钟同步一次。默认值 0 关闭定时同步。

姓名优先使用飞书中文姓名，空值回退到默认姓名。每位成员可以属于多个部门，任务保留创建时的小组分类。同步失败时保留上次成功的名单。

## 发票信息识别

选择 PDF 后，申请和修改表单通过 `POST /api/expenses/invoice-preview` 读取文本层，预览发票号码、开票日期、购买方、销售方、项目、单价、金额、税额和价税合计。预览不会创建报销单。新申请可自动带入价税合计，已手填的报销金额优先。提交时服务器重新解析原件，再应用表单中的 `invoice_edit` JSON 修正值，随报销单一同保存。报销详情和 Excel 导出都会带上这些字段。

扫描件缺少文字时，可在表单中手动填写，或在详情里修正（`PUT /api/expenses/{id}/invoice`）。旧单据已有 PDF 原件但缺少明细时，可在详情点「识别原发票 PDF」（`POST /api/expenses/{id}/recognize?version=当前版本`）。申请人可在待审核、已驳回时编辑自己的发票信息，财务在任何状态都能修正发票字段。

## 报销修改、重提和删除

待审核、已驳回的报销单，申请人本人和财务均可修改用途、金额、小组、发票和付款截图。点「保存修改」调用 `PUT /api/expenses/{id}`，保留当前状态和驳回原因。未替换的凭证沿用原件。已通过和已打款的单据锁定整单修改。

已驳回的单据只有申请人本人能重新提交或删除。「重新提交」调用 `POST /api/expenses/{id}/revise`，清空上次审核信息并回到待审核。确认删除调用 `DELETE /api/expenses/{id}?version=当前版本`，一并清除凭证、发票明细、站内通知和待发卡片。修改、重提和删除均记入审计日志。

报销列表返回单据版本号 `version`。查看凭证时将其放入查询参数，修改发票、保存整单、重提、审核和登记打款时随请求体提交。版本冲突返回 409，刷新后需重新核对金额和凭证。整单修改、删除及历史发票识别必须提供版本号。

修正发票时，省略的字段保留原值，显式传 `null` 表示清空。传入 `items` 会整体替换项目明细，最多 20 行。每行包含 `name`、`quantity`、`unit_price`、`amount`。票面不含税合计、税额和价税合计分别用 `amount`、`tax`、`total`，提交单位为元，返回的 `*_cents` 单位为分。

## 报销核对与导出

报销页支持用空格组合搜索申请人、用途、小组、票号、购销方和项目。财务可跨筛选条件核对同号发票，范围为全队待审核、已通过和已打款的单据。系统按票号提示，分摊报销由财务核实。

财务导出当前筛选结果时，页面向 `POST /api/expenses/export` 提交以单据 UUID 为键、版本号为值的 JSON 对象。服务端核对权限及版本，单据缺失或已更新时返回 409。原有 `GET /api/expenses/export` 仍可按月份、小组和状态导出。

「报销统计」每笔一行，发票价取价税合计，支付价和购买价分别来自填写人核对的付款截图、订单截图。浏览器使用随站点发布的中文识别模型给出候选金额，点选或手填后保存。表单以分提交 `payment_cents` 和 `purchase_cents`，空值清除价格。替换截图时需重新核对对应价格。订单截图 `purchase` 为选填，仍需提供 PDF 发票或付款截图中的至少一项。

首页按可见行汇总，金额总数为三价齐全的各行最低价之和，差价为逐行最高价减最低价。缺价行标黄，计入待补齐笔数，补齐后自动参与计算。申请金额与实际打款按原业务记录统计。财务可在 Excel 中删除「报销明细」和「打款汇总」两张附表，首页公式独立计算。离线改动只保存在该文件中。

## 任务与旧数据升级

队员可以跨组创建任务，全队可查看任务、讨论和附件。每项任务有一名负责人，可添加多名执行人。子任务由指定成员勾选，全部完成后负责人才能提交验收。发起人、相关组长和队长可以验收或退回，自己负责的任务也要经过验收。

后端启动时自动升级 SQLite。原个人任务由创建者负责，已分配任务保留原负责人。每条跨组需求合并为一项任务，按接收组 ID 排序，首位有效负责人负责整项任务，无人接收时由发起人负责。各组任务转为子任务，已提交验收的子任务标记为完成。原需求保留供查阅，旧任务链接可读取合并后的任务、评论和附件。重启会跳过已迁移的需求，包括后来已删除对应任务的需求。

每天北京时间 09:00，站内收件箱提醒负责人和仍有工作待完成的执行人处理当天截止或已逾期的任务。逾期时也提醒相关组长和队长。每人每项任务每天提醒一次，待验收和已完成任务跳过。

## 飞书任务通知

默认关闭。发布飞书应用的机器人能力并开通应用身份权限 `im:message:send_as_bot`，确认 `FEISHU_REDIRECT_URI` 指向正式站点。将 Compose 项目根目录的 `.env` 设为 `FEISHU_NOTIFICATIONS_ENABLED=true`，运行 `docker compose up -d`。本地直接运行时使用 `backend/.env`。

开启后，飞书同步发送截止和逾期提醒，也会通知相关成员处理任务分配、人员或截止日期变更、提及、提交验收、退回和验收通过。后台每 10 秒检查待发记录，发送前校验租户、账号和通讯录，失败后使用同一消息 UUID 在 30 分钟内重试。

开启通知后，可按需启用以下两项。修改环境变量后重新创建后端容器。

- `FEISHU_DIGESTS_ENABLED=true` 在逐项提醒之外，每天 09:00 发送个人待办摘要。周一 09:15 汇总上周可见的研发记录，每 5 分钟检查关键故障和计划依赖风险。仅发送非空摘要，风险发生变化时才提醒。
- `FEISHU_CARD_ACTIONS_ENABLED=true` 使任务卡支持接单、更新进度和提交验收。填好应用与租户信息、`FEISHU_VERIFICATION_TOKEN` 和 `FEISHU_ENCRYPT_KEY` 后，在飞书开放平台的回调配置中启用加密，将请求地址设为正式站点的 `/api/feishu/cards`，订阅新版 `card.action.trigger`。发布后用真实租户验证送达、回调和附件登录回跳。参见[飞书卡片回调](https://open.feishu.cn/document/uAjLw4CM/ukzMukzMukzM/feishu-cards/card-callback-communication)与[回调校验和解密](https://open.feishu.cn/document/event-subscription-guide/callback-subscription/receive-and-handle-callbacks)。
