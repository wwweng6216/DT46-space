# DT46 Space 第二批实施与验收

依据[工作台与研发管理设计稿](../specs/2026-12-19-dt46-space-design.md)，在第一批研发中心内按需加载现场记录与计划。

1. 在 `field.py` 与 `research.py` 接入联调、故障、修复和复测。验证同组两台车状态独立，多个关键故障同时存在时禁止手动覆盖，复测失败重开，全部通过后重新确认车况。
2. 在 `planning.py` 和 `Planning.tsx` 接入赛季节点、项目计划与依赖。验证拒绝环、延期影响传递、原日期保留与受限任务隔离。
3. 在 `Research.tsx` 接入现场快记和详情。用第一批的样例库升级，检查普通队员、项目管理者和队长在手机和桌面端的操作。
4. 在 backend 跑 `uv run --locked --offline python -m unittest discover -s tests -q`，在 frontend 跑 `npm test -- --reporter=dot` 与 `npm run build`。用隔离数据、两核和 20 并发检查研发读取 P95 及内存占用。
