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
