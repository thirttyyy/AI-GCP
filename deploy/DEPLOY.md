# 在本机运行 AI-GCP

[首页](../README.md) · [演示手册](../docs/demo.md) · [环境变量示例](../.env.example) · [安全说明](../SECURITY.md)

以下命令都从仓库根目录执行。选择一种运行方式即可。请使用虚构材料，保持端口绑定在回环地址。任何能访问页面的人都能切换演示身份，包括可重置数据库的机构办身份。

## Docker Compose

准备 Docker 和 Compose 2.24 或更高版本。配置使用了可选的 `env_file`，版本要求见 [Docker 官方说明](https://docs.docker.com/compose/how-tos/environment-variables/set-environment-variables/)。默认启动无需创建 `.env`。

```sh
docker compose version
docker compose config --quiet
docker compose up -d --build --wait
docker compose ps
```

访问 [工作台](http://127.0.0.1:8088/) 和 [健康检查](http://127.0.0.1:8088/health)。应用和 nginx 各有健康检查。镜像构建时运行 Python 测试，运行阶段使用非 root 用户。应用容器仅在 Compose 网络中提供 8000 端口，nginx 将请求转发给它。

| 操作 | 命令 |
| --- | --- |
| 查看最近的本地日志 | `docker compose logs --tail 60 app nginx` |
| 修改本地配置后重建容器 | `docker compose up -d --force-recreate --wait` |
| 查看演示账号 | `docker compose exec app python -m app.cli users` |
| 停止并保留数据卷 | `docker compose down` |

`PUBLIC_PORT` 默认值为 `8088`。若端口被占用，在 `.env` 设置另一个可用端口，再运行启动命令。Compose 会将数据库和上传目录固定到命名卷 `aigcp-data`，容器内分别是 `/app/data/aigcp.db` 和 `/app/data/uploads`。实际卷名受 Compose 项目名影响。

**想要一份独立的新演示库？** 先停止原项目以释放端口，用另一个项目名运行 `docker compose -p ai-gcp-sandbox up -d --build --wait`。此后对该项目执行的命令也带上 `-p ai-gcp-sandbox`。原卷会保留。

### 已有宿主机 nginx

默认方案已包含 nginx。若本机已有 nginx，先停掉默认方案，再只启动应用服务。

```sh
docker compose -f docker-compose.yml -f deploy/compose.host-nginx.yml up -d --build --wait app
```

使用 [宿主机站点示例](nginx/host-site.conf) 在本地转发。确认监听地址、端口和现有站点没有冲突，再按你的 nginx 安装方式测试与重载配置。`APP_PORT` 控制此模式下的应用端口，修改时同步更新 `proxy_pass`。为稽查问答保留流式传输设置与超时配置。停止时使用相同的两个 `-f` 参数。

## Python 开发环境

推荐 Python 3.12。仓库使用原生浏览器 ES 模块，运行工作台无需 Node.js。

**Windows PowerShell** 可直接调用虚拟环境的解释器，无需更改脚本执行策略。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.web.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

**macOS / Linux**

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app.web.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

访问 [本机 8000 端口](http://127.0.0.1:8000/)。默认数据在 `data/aigcp.db` 和 `data/uploads/`，与 Docker 命名卷相互独立。保留单进程运行，进行中的任务和轮询状态保存在进程内。

## 模型与数据流

默认不连接模型。需要模型时，将 [.env.example](../.env.example) 复制为根目录下的 `.env`，仅在本地填写。不要覆盖已有配置。修改后重启 Python 进程或重建容器。

| 变量 | 用途 |
| --- | --- |
| `LLM_BASE_URL` | 兼容 Chat Completions 的服务前缀，例如服务要求的 `/v1` 前缀。客户端自动补齐 `/chat/completions`，也接受已带该路径的地址 |
| `LLM_API_KEY`、`LLM_REVIEW_MODEL` | 令牌与审阅模型名。只有这两项和服务地址都提供后才启用模型 |
| `LLM_EXTRACT_MODEL`、`LLM_FALLBACK_MODEL` | 可选的抽取模型和备用模型。抽取模型留空时使用审阅模型 |
| `LLM_ENDPOINT_LABEL` | 展示给演示者的服务名称。请使用不含内部地址的标签 |
| `LLM_TIMEOUT`、`LLM_MAX_CONCURRENCY` | 默认超时 300 秒，最大并发 1。若提高超时，同步检查对应 nginx 配置 |
| `LLM_CACHE` | 默认 `off`。开启时成功的模型回答会保存在本地数据库中，可能随备份留存 |

启用外部模型时，相关文档正文、病程片段、提问、稽查事件等可能发送给指定服务，并产生费用。按需配置可信的测试服务，只使用虚构数据。网络请求的目的地址由你控制，Docker 容器中的 `127.0.0.1` 指向该容器自身。

在已激活的 Python 环境执行 `python -m app.cli doctor`，或执行 `docker compose exec app python -m app.cli doctor`。已配置时会为各模型发出最小测试请求，请查看逐项结果。未配置时显示本地规则模式，仍可进行访视质控、签发模拟 Query 和生成报告模板。

## 本地设置

| 变量 | 默认行为 |
| --- | --- |
| `SECRET_KEY` | 未设置或留空时，每次启动随机生成 Cookie 签名密钥，重启后身份选择可能失效。需要持久化时可按示例中的命令生成独立随机值 |
| `DEMO_IDENTITY_SWITCH` | 默认开启模拟身份切换。关闭后仍有默认身份，不能用作身份认证 |
| `PERMISSION_MODE` | `confirm` 送审，`plan` 只存草稿，`readonly` 禁止生成提案。仅管控提案 |
| `AUTO_SEED` | 默认自动为新库导入示例。若关闭，需要手动运行 `python -m app.cli init` 导入演示身份 |
| `SEED_SHIFT_TO_TODAY` | 默认在首次导入时平移日期。修改后已有记录不会自动变化 |
| `DATABASE_URL` | Python 模式下默认为 `sqlite:///data/aigcp.db`。Compose 模式使用卷内的固定路径 |

## 检查、备份与更新

在装好依赖的 Python 环境执行以下命令。第一条适合默认 Compose，第二条适合 Python 开发服务器。选择一条运行即可。

```sh
python scripts/smoke_demo.py
python scripts/smoke_demo.py --port 8000
```

默认只检查服务、静态文件和演示数据。**`--exercise` 会写入三条质控提案并签发其中一条模拟 Query**，仅在独立、全新、未配置模型的 `confirm` 演示库中使用。重复运行前请另建独立项目。

- 使用默认 Compose 且应用正在运行时，可在 Bash 执行 `bash deploy/backup.sh`。脚本通过 SQLite 备份接口生成快照并检查完整性，保存到 `backups/`。快照含数据库中的演示缓存，不含上传原件和 `.env`。如需保留原件，请在没有写入时另行保存上传目录。备份由你管理和清理。
- 更新默认 Compose 前先备份。在 Git 工作副本中执行 `bash deploy/update.sh`，仅接受快进更新并重新构建。宿主机 nginx 模式请使用前述双配置命令更新应用。
- 发现数据库结构版本不匹配时，启动会中止并保留现有表。保存原库和原件，再使用新项目名或独立空库验证新版本。此仓库不包含通用升级迁移器。
- 「设置 → 重置演示数据」需要机构办身份。命令行也可运行 `python -m app.cli reset`。**重置会清空业务数据和稽查轨迹，删除当前库登记且未改变的上传原件，然后重新导入示例。** 演示缓存保留，可在设置中单独清理。重置前先停止其他操作、备份并确认使用的是目标演示库。
