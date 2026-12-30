# 参与 AI-GCP

[首页](README.md) · [演示手册](docs/demo.md) · [架构与规则](docs/architecture.md) · [安全报告](SECURITY.md)

我们欢迎临床研究团队和开发者一起描述、复现和改进工作流程。可以用中文或英文提交 Issue 与 Pull Request。第一次参与，用一条可以复现的虚构记录就很好。

## 从一个具体问题开始

假设王CRC 发现一项检查被判定为超窗。写明访视窗口为 D15 ± 2 天，检查在 D17 完成，预期不触发 R-011。将检查日改为 D18 时，预期提示超窗 1 天。这样临床团队可以核对规则，开发者可以直接写测试。

请先查看 [现有 Issue](https://github.com/thirttyyy/AI-GCP/issues)。发现缺陷用 [问题模板](https://github.com/thirttyyy/AI-GCP/issues/new?template=bug_report.yml)，提议场景用 [建议模板](https://github.com/thirttyyy/AI-GCP/issues/new?template=feature.yml)。如有机构特定要求，请用虚构情境说明适用范围。任何报告中都不要包含真实病历、医院文件、账号、内部服务地址或令牌。

## 可以认领的第一步

以下是建议方向，欢迎先在 Issue 中说明准备做哪一项，避免重复工作。

| 方向 | 起点 | 怎样判断完成 |
| --- | --- | --- |
| Python 规则测试 | [test_qc.py](tests/test_qc.py) 中的 `S007_V3` | 覆盖心电图恰在上下界、早一天、晚一天四种输入，区分访视和单项检查 |
| 浏览器可访问性 | [visits.js](app/web/static/js/visits.js) · [core.js](app/web/static/js/core.js) | 用键盘从访视进入核对弹窗，关闭后能回到原触发按钮，并说明如何复测 |
| 文件提取 | [files.py](app/files.py) · [test_selfservice.py](tests/test_selfservice.py) | 用构造文本复现表格换行或标点问题，比较修复前后的提取与原句核对结果 |
| 模型可靠性 | [guards.py](app/agent/guards.py) · [test_agent.py](tests/test_agent.py) | 用假模型返回含错误日期或编号的文本，断言系统能标记或拒绝错误内容 |
| 临床工作流 | [演示案例](examples/README.md) · [审批路径](app/workflow/machine.py) | 写清哪个角色在什么状态下应能或不能执行一个动作，附一组虚构输入和预期轨迹 |

## 开发与验证

1. Fork 仓库，克隆自己的副本，为一个问题新建分支。按照 [本地运行指南](deploy/DEPLOY.md) 创建 Python 3.12 虚拟环境并激活。
2. 运行以下命令建立基线。单元测试和集成测试使用虚构数据与模拟模型，无需 API 密钥。前端直接使用浏览器 ES 模块。

```sh
python -m pip install -r requirements.txt
python -m pip check
python -m unittest discover -s tests -v
```

3. 修改一条规则时，可先运行 `python -m unittest tests.test_qc -v`。改动审批、权限或写入时，要同时覆盖成功和被拒绝的路径。改变界面时，按 [演示手册](docs/demo.md) 用两种身份复测桌面和窄屏页面。
4. 逐个暂存需要提交的文件，再检查实际将提交的内容。发布检查读取 **Git 暂存区**，未暂存的修改不会纳入检查。

```sh
git diff --cached --stat
git diff --cached --check
python scripts/check_release.py
git diff --cached
```

扫描器会检查常见令牌、内网地址、用户目录、文档标识和相对链接。请另行检查截图、文件属性、日志及文本上下文。测试和公开示例都只使用自行构造的虚构数据。

## 可选的浏览器验收

[浏览器脚本](scripts/smoke_browser.py) 使用无头 Chromium 和虚构文件，先延迟最后一份文件的响应，再模拟第二份文件提交失败。它会检查重试时能否跳过第一份文件，接着由不同角色完成研究启动，并核对 SAE 报告的三个版本。

**脚本会创建研究并执行模拟签名**。仅在独立、全新、未配置模型的演示库运行。以下 Bash 和 PowerShell 命令使用默认端口 8088，执行前先确认端口空闲、没有自定义环境变量或本地配置。

```sh
docker compose -p ai-gcp-browser up -d --build --wait
python -m pip install -r scripts/requirements-browser.txt
python -m playwright install --only-shell chromium
python scripts/smoke_browser.py --exercise
docker compose -p ai-gcp-browser down
```

停止服务后测试卷仍会保留。再次运行时请选用新的 Compose 项目名。若改用独立的 Python 服务，将脚本命令改为 `python scripts/smoke_browser.py --exercise --port 8000`。这些依赖仅用于测试，不会装入应用镜像。

## 提交 Pull Request

- 一次解决一个问题。写明影响的角色、复现步骤、修改前后结果、运行过的命令与剩余限制。
- 新增规则请保留可核对证据、版本及边界条件。修改模型提示时，请提供确定性测试和模型不可用时的行为。
- 不要在浏览器端绕过服务端角色检查。审批、签名和医学判断由指定的人完成。提交 UI 截图前隐藏个人路径、其他标签页与账号信息。
- 按 [PR 模板](.github/PULL_REQUEST_TEMPLATE.md) 自查。欢迎在评审中指出遗漏，也请尊重对方的专业经验，用可复现的输入讨论差异。

本仓库采用 [MIT](LICENSE)。请确认你有权按该许可分享提交的代码和材料，并保留必要的来源说明。敏感缺陷请遵循 [安全报告方式](SECURITY.md)。

## For English-speaking contributors

Issues and pull requests in English are welcome. Try the [two-role walkthrough](README.en.md), then send a small change with synthetic inputs, expected behavior and the tests you ran. Report confidential issues privately. Never attach real study records or credentials.
