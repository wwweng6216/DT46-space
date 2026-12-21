# 统一任务管理实施与验收

1. 在 backend/tests 新增跨角色接口测试。普通成员派发、移交、勾选和验收均经过真实路由，覆盖越权和版本冲突。
2. 在 tasks.py 扩展任务详情、执行人、子任务和权限，daily.py 和看板共享六种筛选。用同一批账号比对列表和看板。
3. 在 task_files.py 和 collaboration.py 中实现暂存、归属校验、富文本协作和验收。验证附件重试、租户隔离、历史下载。
4. 在 task_migration.py 中合并原需求并保留旧引用，使用独立 SQLite 数据库连续启动两次，核对历史记录和附件。
5. 在 inbox.py 和 scheduler.py 中区分站内动态与飞书重要事件，测试去重和失效。
6. 在 TaskEditor、TaskDetail 和 Workspace 中统一编辑、详情与视图。执行 npm --prefix frontend test、npm --prefix frontend run build 和 uv run --directory backend --locked python -m unittest discover -s tests。用浏览器验证真实本地接口和移动端布局。
