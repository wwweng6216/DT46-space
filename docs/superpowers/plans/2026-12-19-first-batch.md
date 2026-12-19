# DT46 Space 首批实施与验收

依据[工作台与研发管理设计稿](../specs/2026-12-19-dt46-space-design.md)，在现有 FastAPI、SQLite WAL 和 React Query 上分步接入。数据迁移只增表，保留原任务接口，使用隔离库验收。

1. 在 backend/app/modules/daily.py 增加今日清单、成员按日置顶与分页历史。复用任务权限和序列，过滤已派给别人及待验收的任务。在 collaboration.py 开放待开始直接提交。用 tests 覆盖返工、重复操作、跨日与隐私。
2. 在 frontend/src/Workspace.tsx 接入今日清单和历史分页，复用 TaskDetail.tsx 的成果提交与缓存刷新。桌面和手机分别校验两次点击交付，旧任务链接与全局搜索仍能打开历史任务。
3. 在 backend/app/modules/research.py 建立赛季、项目、项目成员、车辆参赛、车况、里程碑、任务关联及项目授权。用真实测试账号验证同构车共享任务、不同车况及撤权。
4. 在 frontend/src/Research.tsx 接入研发总览和详情。使用真实 API 验证建项目、授权、派发、历史任务关联、更新车况。
5. 在 backend 执行 `uv run --locked python -m unittest discover -s tests`，在 frontend 执行 `npm test` 和 `npm run build`。用临时库和浏览器核对操作链路，用两核限制、历史任务和混合请求验证性能。
