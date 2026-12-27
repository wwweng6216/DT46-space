# 文件管理实施与验收

1. 在 `backend/tests/test_task_files.py` 通过真实上传、发评论和归档路由建立数据。先验证文件列表缺失，再在 `file_library.py` 实现权限过滤、大小汇总、搜索、排序和分页，覆盖旧单附件与数据库原件。
2. 在 `task_files.py` 增加回收记录。让任务、评论、附件读取和过期清理共享有效附件条件。在 `file_library.py` 复核来源版本、权限、正文引用和剩余内容。测试删除、旧链接失效、恢复、彻底删除和定时清理。
3. 在 `Workspace.tsx` 接入按需加载的文件页，复用 `TaskContent.tsx` 的媒体组件、现有任务详情与对话框。用隔离帐号在桌面和手机上操作，检查筛选、定位、预览与回收。
4. 执行 `uv run --directory backend --locked python -m unittest discover -s tests`、`npm --prefix frontend test` 和 `npm --prefix frontend run build`。用旧库升级副本核对回收站文件备份与恢复。
