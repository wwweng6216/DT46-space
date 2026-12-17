# 战队极简协同空间（Team Space）项目目标与整体框架

## 1. 项目背景与核心目标

### 1.1 项目背景
飞书原生的“多维表格 + 审批”功能虽然零成本，但界面层级深、企业级概念重，在战队高频的日常协作场景中不够精简。本项目旨在通过**飞书开放平台“企业自建应用”**机制，将自研的极简响应式网页（H5）挂载到飞书工作台，实现类似“青云空间”的清爽交互体验。

### 1.2 核心目标
* **极简交互与双端适配**：一套代码同时适配 PC 端与手机端（飞书内置浏览器），采用现代 SaaS 极简风格（浅灰白底色、1px 细边框、清晰留白）。
* **聚焦核心业务**：优先打通 **任务与进度管理**、**报销申请与审核**、**工作台数据概览** 三大高频场景，砍掉冗余功能。
* **多模块联动与动态收件箱**：构建基于事件驱动的动态流与个人收件箱，实现操作日志留痕、个人未读/已读状态管理，以及超期任务的定时自动提醒（结合飞书机器人推送）。
* **低成本与易交接**：严格控制资源占用，确保在单台 **2 核 2G 云服务器** 上稳定运行；采用清晰的模块化结构，降低高校战队换届时的维护与交接成本。

---

## 2. 技术选型与部署架构

### 2.1 技术栈选型（适配 2 核 2G 单机）

| 层级 | 技术选型 | 选型理由 |
| :--- | :--- | :--- |
| **前端界面** | React (TypeScript) + Vite + Tailwind CSS + shadcn/ui | 组件风格与目标极简视觉高度一致；支持响应式双端布局；打包后为纯静态文件，不占服务器内存。 |
| **状态与请求** | TanStack Query + Zustand + Axios | 轻量高效地管理服务端缓存、列表刷新与全局登录态。 |
| **后端框架** | Python (FastAPI) + SQLAlchemy + uv | 开发效率高，自带 Swagger 接口文档，类型校验严格；运行内存占用低。 |
| **数据库** | SQLite (WAL 模式) 或 PostgreSQL | 几十人规模用 SQLite 零运维、单文件备份最省事；如需更强 JSON 查询与并发可选 PostgreSQL。 |
| **定时任务** | APScheduler | 进程内轻量调度，每天定时扫描超期/临期任务并触发提醒事件。 |
| **反向代理** | Nginx | 统一接管 HTTPS (443) 请求，托管前端静态文件并反向代理 `/api/*` 至后端，避免跨域。 |
| **外部集成** | 飞书开放平台 API (OAuth 免登 + 机器人消息卡片) | 省去独立账号密码体系，实现工作台一键无感免登与关键事件消息触达。 |

### 2.2 网络与部署流向

```text
[飞书 PC / 手机端 (内置浏览器)]
              │  统一访问 https://你的域名
              ▼
      [ Nginx (443端口) ]
       ├── 访问网页路径 (/, /tasks, /assets/*)
       │        └──▶ 直接返回 frontend/dist 静态文件 (HTML/JS/CSS)
       │
       └── 访问接口路径 (/api/*)
                └──▶ 反向代理至后端进程 (127.0.0.1:8000)
                                  ├──▶ 读写本地数据库 (SQLite / PostgreSQL)
                                  ├──▶ 读写压缩后的发票图片 (uploads/)
                                  └──▶ 调用飞书开放平台 API (免登 / 发卡片)
```

---

## 3. 核心架构设计

### 3.1 事件总线解耦（发布-订阅模式）
为避免多模块联动时代码耦合，后端采用**单体模块化 + 进程内事件总线（Event Bus）**设计：
* **业务模块（发布者）**：任务、报销等模块彼此独立，仅负责修改自身业务表，并在关键动作完成后向 `Event Bus` 抛出标准事件（如 `task.completed`、`reimbursement.approved`）。
* **联动模块（订阅者）**：由 `inbox/listeners.py` 统一订阅所有事件，自动执行三件事：
  1. 写入全局动态日志表。
  2. 计算接收人列表，写入个人收件箱表（置为未读）。
  3. 对高优先级事件异步调用飞书 API 推送消息卡片。

### 3.2 动态与收件箱分离模型
使用通用的**多态关联** `(entity_type, entity_id)` 代替硬编码外键，便于后续无缝扩展新模块（如 Bug、审图、车辆等）：
* `users`：存飞书 `open_id`、姓名、头像、所属小组、角色权限。
* `tasks` / `reimbursements`：各自独立的业务主表。
* `activity_logs`（全局动态表）：记录客观操作事实（操作人、动作、目标类型与 ID、变更快照 JSON、时间戳）。
* `notifications`（个人收件箱表）：管理个人已读状态（接收人、关联的 `activity_id`、是否已读、已读时间），确保成员间的“已读/未读”状态互不干扰。

---

## 4. 项目整体目录结构（Monorepo 单仓库）

```text
team-space/
├── frontend/          # 前端工程 (React + TypeScript + Vite + Tailwind + shadcn/ui)
├── backend/           # 后端工程 (Python FastAPI + SQLAlchemy + uv)
├── deploy/            # 线上部署与运维脚本 (Nginx、守护进程、数据备份)
├── .env.example       # 环境变量模板（提交到 Git，不含真实密钥）
└── README.md          # 本地启动命令、接口规范与换届交接说明
```

### 4.1 前端目录结构（`frontend/`）

```text
frontend/
├── index.html                   # 单页应用入口 HTML，引入飞书 JS-SDK
├── package.json                 # 前端依赖列表与构建脚本
├── vite.config.ts               # 打包配置 + 本地开发 /api 反向代理规则
├── tailwind.config.ts           # Tailwind CSS 主题色与样式配置
└── src/
    ├── main.tsx                 # React 挂载入口
    ├── App.tsx                  # 全局路由表、Query 上下文、未登录拦截
    ├── api/                     # 接口请求层（与后端路由一一对应）
    │   ├── client.ts            # 封装请求：自动附加 JWT Token、统一处理 401 过期
    │   ├── auth.ts              # 飞书免登换取 Token、获取当前登录用户信息
    │   ├── inbox.ts             # 拉取收件箱、未读数、标记已读/全部已读
    │   ├── tasks.ts             # 任务与进度的增删改查、状态流转
    │   └── reimbursements.ts    # 提交报销、上传发票、财务审批接口
    ├── layouts/
    │   └── MainLayout.tsx       # 响应式骨架：PC 左侧固定导航，手机端折叠为抽屉或底部栏
    ├── components/              # 复用组件库
    │   ├── ui/                  # shadcn/ui 基础组件
    │   └── common/              # 业务通用组件
    │       ├── UserAvatar.tsx   # 成员头像与小组标签
    │       ├── StatusBadge.tsx  # 状态徽章（在做、已超期、待验收、已核对）
    │       └── ImageUpload.tsx  # 发票上传组件（内置前端 Canvas 压缩）
    ├── pages/                   # 页面视图层
    │   ├── LoginCallback.tsx    # 飞书 OAuth 回调中转页
    │   ├── Workspace.tsx        # 工作台首页（顶部 4 张统计卡 + 动态收件箱列表）
    │   ├── Tasks.tsx            # 任务与进度列表/看板页
    │   └── Reimbursements.tsx   # 报销申请单、历史记录与财务审核页
    ├── stores/
    │   └── useAuthStore.ts      # 全局状态管理（当前用户身份、角色权限）
    └── types/
        └── index.ts             # TypeScript 数据类型定义
```

### 4.2 后端目录结构（`backend/`）

```text
backend/
├── pyproject.toml               # Python 项目与依赖声明（uv 管理）
├── uv.lock                      # 锁定依赖版本
├── alembic/                     # 数据库表结构迁移记录
├── uploads/                     # 本地存储压缩后的报销发票图片（不进 Git）
└── app/
    ├── main.py                  # FastAPI 启动入口：挂载路由、事件监听器、定时任务
    ├── core/                    # 基础设施层
    │   ├── config.py            # 读取 .env 环境变量
    │   ├── database.py          # 数据库连接引擎与会话管理
    │   ├── security.py          # JWT 签发与解析、接口鉴权与角色校验
    │   ├── event_bus.py         # 进程内轻量事件总线（发布/订阅中心）
    │   ├── scheduler.py         # APScheduler 定时扫描超期任务
    │   └── storage.py           # 发票图片安全落盘与鉴权读取
    ├── integrations/
    │   └── feishu.py            # 飞书免登、Token 缓存、机器人卡片推送
    └── modules/                 # 业务模块层（按业务域隔离）
        ├── users/               # 人员与小组模块 (models / schemas / router)
        ├── tasks/               # 任务与进度模块 (models / schemas / service / router)
        ├── reimbursements/      # 报销模块 (models / schemas / service / router)
        └── inbox/               # 动态与收件箱模块
            ├── models.py        # activity_logs 和 notifications 表
            ├── schemas.py       # 动态流与未读数返回格式
            ├── listeners.py     # 订阅各模块事件：写动态、发收件箱、推飞书
            └── router.py        # 收件箱查询、标记已读/全部已读路由
```

### 4.3 部署与运维目录（`deploy/`）

```text
deploy/
├── nginx.conf                   # 托管静态文件 + /api 转发 + HTTPS 配置
├── team-space.service           # systemd 守护进程配置（自动拉起）
└── backup.sh                    # 定时备份脚本（打包数据库与 uploads 目录）
```

---

## 5. 开发推进路线与避坑清单

### 5.1 分阶段开发（MVP 优先）
1. **阶段一（本地 0 成本底座）**：在飞书开放平台配置 `http://127.0.0.1:8000` 调试地址，完成 `feishu.py` 免登、`users` 表及前端工作台空壳。
2. **阶段二（首个联动闭环）**：实现 `tasks` + `event_bus` + `inbox`，跑通“建任务 $\rightarrow$ 改状态 $\rightarrow$ 写动态与收件箱 $\rightarrow$ 前端未读更新”。
3. **阶段三（扩展与上线）**：接入 `reimbursements`（含前端图片压缩与 Excel 导出）和 `scheduler` 定时提醒；部署至阿里云 2 核 2G 服务器并配置域名、HTTPS 与自动备份。

### 5.2 关键避坑提醒
* **禁止在 2G 服务器上执行前端打包**：在本地或 GitHub Actions 构建出 `frontend/dist` 后再上传，防止内存溢出（OOM）导致服务器卡死；同时建议在服务器开启 2GB~4GB Swap 虚拟内存。
* **发票图片必须前端压缩**：上传前通过 Canvas 将手机原图压缩至 200KB~300KB，节省磁盘空间与加载带宽。
* **权限校验必须在后端完成**：前端隐藏按钮仅优化体验，所有关键操作（如报销审核）必须在后端校验用户角色。
* **定期异地备份**：配置 `crontab` 每天凌晨运行 `backup.sh`，将数据库和发票目录压缩备份至私有仓库或对象存储，防止单机故障丢失账目。