![AI-GCP 临床试验 AI 工作台。S007 的访视在窗口内，心电图晚了两天。](docs/images/visit-window.svg)

# AI-GCP · 临床试验 AI 工作台

[![CI](https://github.com/thirttyyy/AI-GCP/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/thirttyyy/AI-GCP/actions/workflows/ci.yml)　[English](README.en.md) · [图文演示](docs/demo.md) · [架构与规则](docs/architecture.md) · [部署指南](deploy/DEPLOY.md) · [参与贡献](CONTRIBUTING.md) · [MIT](LICENSE)

**访视按时完成，为什么心电图仍然超窗？** 在示例研究里，S007 于 12 月 21 日按计划到访。方案允许前后各 2 天，心电图却在 25 日才完成。只检查访视日期，就会漏掉这条偏差。

AI-GCP 是一个围绕药物临床试验质量管理规范（GCP）工作流程的开源原型。它把质控发现放回原始记录旁边，让研究团队核对证据、修改草稿、分角色签发数据质疑（Query），最后回读写入结果。**无需模型密钥即可走完这条流程。**

![S007 访视 3 的质控结果。左侧是三项规则发现，右侧是 eCRF、检验和病程记录。](docs/images/visit-qc.png)

> [!IMPORTANT]
> 仅供本地开发与虚构数据演示。角色可自由切换，签名、电子数据采集系统（EDC）、临床试验管理系统（CTMS）和安全报告均为模拟。请勿上传真实受试者资料、用于诊疗或正式申报，也请勿直接暴露到公网。

## 跑起来

安装 Docker 和 Compose 2.24 或更高版本后，在终端运行以下命令。

```sh
git clone https://github.com/thirttyyy/AI-GCP.git
cd AI-GCP
docker compose up -d --build --wait
```

打开 [本地工作台](http://127.0.0.1:8088/)。首次启动会导入 **3 项研究、8 个演示身份、14 名虚构受试者和 84 次访视**。退出时运行 `docker compose down`，下次启动仍会保留进度。

<details>
<summary>也可以直接用 Python 3.12 运行，无需构建前端</summary>

克隆并进入仓库后创建虚拟环境。

```sh
python -m venv .venv
```

Windows PowerShell 执行 `.\.venv\Scripts\Activate.ps1`，macOS 或 Linux 执行 `source .venv/bin/activate`。然后运行以下命令。

```sh
python -m pip install -r requirements.txt
python -m uvicorn app.web.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

打开 [Python 本地工作台](http://127.0.0.1:8000/)。两种启动方式默认使用各自的 SQLite 数据库。

</details>

## 第一条 Query，从发现到签发

1. 用默认身份 **王CRC** 进入「研究」，打开 **GCP-2026-001 → 访视与 eCRF**，找到 **S007 · 访视 3**，点击「规则质控」。
2. 核对三条发现。心电图超窗 2 天，ALT 达参考上限的 2.3 倍且超过 48 小时仍未判定临床意义，AST 同样缺少判定。打开第一条发现关联的提案，确认并提交。
3. 切换到 **赵DM**，在「我的待办」打开同一提案，检查措辞并「签发并写入 EDC」。提案变为「已核验」，新 Query 在模拟 EDC 中处于「待回复」。
4. 打开「质控与稽查」，按新编号回看审阅、签发和核验记录。示例日期随首次导入日移动，请按受试者和访视编号定位。

![已核验的质控提案，保留规则证据、人工审批步骤、Query 编号和执行记录。](docs/images/approval.png)

## 还能试什么

| 场景 | 在工作台里做什么 | 适合从哪里读代码 |
| --- | --- | --- |
| 研究立项 | 载入 GT-417 的 9 份虚构文件，找出例数冲突、版本不一致和两项缺件 | [立项规则](app/workflow/startup.py) |
| 研究启动 | 跟踪科学性审查、伦理、合同与人类遗传资源事项，检查启动前置条件 | [启动服务](app/services/startup.py) |
| 访视与质控 | 核对访视计划，登记受试者，对照电子病例报告表（eCRF）、检验与病程 | [质控规则](app/workflow/qc.py) |
| 严重不良事件（SAE） | 从源记录生成报告模板，对比初稿、核对版和主要研究者签署版 | [安全报告](app/services/sae.py) |
| 角色待办与稽查 | 切换身份查看待办，按对象追溯谁在何时做了什么 | [审批状态机](app/workflow/machine.py) · [稽查检索](app/services/ask.py) |

完整流程、另外 5 张界面实拍和可核对的预期结果见 [图文演示](docs/demo.md)。

## 模型参与哪一步

默认使用本地规则、模板和检索。可将 [.env.example](.env.example) 复制为 `.env`，配置 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_REVIEW_MODEL`，重启后试用原句抽取、伦理要点预检、Query 回复草拟和带事件编号的稽查问答。详见 [模型与数据流](deploy/DEPLOY.md#模型与数据流)。

启用后，相关材料正文和记录会发送到你配置的模型服务。代码会检查部分输出的原句、编号、日期和数值。**医学判断、受理和签名始终由人完成。** 模型返回的文本仍需核查。

## 一起共建

我们希望把临床团队遇到的细节变成**可以复现、可以测试的工程问题**。例如，给心电图补一组窗口边界测试，或让键盘用户能更快地从发现跳到原始记录。

- **熟悉临床研究**　用几条虚构记录说明哪里会误报、漏报，以及谁应当复核。[提交场景建议](https://github.com/thirttyyy/AI-GCP/issues/new?template=feature.yml)
- **写 Python 或前端**　从 [贡献指南](CONTRIBUTING.md) 选一个小任务，沿着 [代码地图](docs/architecture.md) 找到规则、接口、页面和测试。
- **发现问题**　附上角色、演示编号、复现步骤和预期结果。[报告缺陷](https://github.com/thirttyyy/AI-GCP/issues/new?template=bug_report.yml) · [私下报告安全问题](SECURITY.md)

项目采用 [MIT 许可证](LICENSE)。模型调用、文本处理等部分模块改编自 allMessAI，相关来源说明保留在源码中。
