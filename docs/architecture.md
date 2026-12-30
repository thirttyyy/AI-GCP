# 架构与规则

[首页](../README.md) · [演示手册](demo.md) · [参与贡献](../CONTRIBUTING.md)

读代码时可以跟着一条心电图超窗提案走。一次点击会触发三项彼此独立的判断。检查日期是否超出窗口？是否已经提出过相同问题？哪个角色现在有权签发？

```mermaid
flowchart TD
    UI["访视与 eCRF"] --> API["FastAPI · 检查身份和可见范围"]
    API --> QC["质控任务 · 读取访视、检验和已有 Query"]
    QC --> R["本地规则 · 比对日期与字段"]
    QC -. 可选 .-> AI["模型 · 从病程提取候选症状"]
    AI --> G["核对原句与已有 AE"]
    G --> F["汇总发现 · 检查重复和规则状态"]
    R --> F
    F --> P["提案 · 附来源和草稿"]
    P --> C["CRC / PI / Sub-I 审阅"]
    C --> D["DM / CRA 签发"]
    D --> W["写入模拟 EDC"]
    W --> V{"回读一致？"}
    V -->|是| Y["已核验"]
    V -->|否| N["执行失败"]
    C -->|拒绝并说明原因| X["已拒绝"]
    D -->|拒绝并说明原因| X
```

图中画的是默认 `confirm` 模式下的 `query.send`。执行、核验、修改、拒绝及签名都有相应的稽查记录。其他动作有各自的审批路径。

## 从点击到核验

| 步骤 | 入口 | 值得关注的判断 |
| --- | --- | --- |
| 1. 点击「规则质控」 | [visits.js](../app/web/static/js/visits.js) · [jobs.js](../app/web/static/js/jobs.js) | 发起 `POST /api/visits/{visit_id}/qc`，轮询 `GET /api/jobs/{job_id}` |
| 2. 查询上下文 | [main.py](../app/web/main.py) · [services/qc.py](../app/services/qc.py) | 当前用户能否访问这项研究，哪些检验和记录属于这次访视 |
| 3. 判断窗口 | [workflow/qc.py](../app/workflow/qc.py) | `check_visit` 将实际访视日与单项检查日分别和窗口比对 |
| 4. 生成提案 | [services/qc.py](../app/services/qc.py) · [proposals.py](../app/services/proposals.py) | 是否已有待处理记录、是否由未关闭 Query 覆盖、该规则能否继续提出建议 |
| 5. 人工操作 | [proposals.js](../app/web/static/js/proposals.js) · [machine.py](../app/workflow/machine.py) | `POST /api/proposals/{pid}/act` 在服务端重新校验状态、角色、确认和阻断项 |
| 6. 写入与回读 | [services/qc.py](../app/services/qc.py) · [audit.py](../app/audit.py) | `_exec_query_create` 写入后，由 `_verify_query_create` 对照记录并保存核验结果 |

### 规则边界

- **R-010 与 R-011** 分别检查访视与单项检查。窗口上下界都包含在内。心电图刚好落在上界时不应报警，次日完成才晚 1 天。
- **R-012 与 R-013** 检查未判定临床意义的异常检验。前者针对超过参考上限 2 倍且超过 48 小时的 ALT 或 AST。已被前者覆盖的值不重复提出一般异常。
- **R-014** 检查 eCRF 必填字段。**R-015** 接收模型抽取的症状候选，通过原句核对后与已登记的不良事件比对。候选仍需研究者判断。
- 同一研究中，同一规则连续 3 次被判为误报后，后续只提示，暂停生成提案。规则状态与人工复核记录可追溯。

## 审批由代码决定

[角色表](../app/roles.py) 定义动作范围。[PLAYBOOK](../app/workflow/machine.py) 固定每一步的角色与签名含义。[提案服务](../app/services/proposals.py) 处理状态变化和持久化。AI 服务账号没有审批角色。

| 动作 | 第一环节 | 第二环节 | 模拟写入 |
| --- | --- | --- | --- |
| `study.create` | 机构办形式审查、受理 | 无 | CTMS 研究记录 |
| `query.send` | CRC、PI 或 Sub-I 核对发现 | DM 或 CRA 签发 | EDC 新 Query |
| `query.answer` | CRC、PI 或 Sub-I 核对回复 | 无 | EDC 回复，DM 或 CRA 另行关闭 |
| `sae.report` | CRC 或 Sub-I 核对事实 | PI 进行医学判断并签名 | 本地安全报告记录 |

`PERMISSION_MODE` 决定提案的起点。`readonly` 禁止生成提案，`plan` 将提案留在草稿，`confirm` 送入指定角色的审批环节。该开关不提供登录鉴权，也不会让整个应用或数据库变成只读。

## 其他模块

| 目录 | 职责 |
| --- | --- |
| [app/workflow](../app/workflow) | 纯业务规则，包括待办、启动条件、访视排程、质控、SAE 和状态转换。优先从这里写边界测试 |
| [app/agent](../app/agent) | 模型客户端、可选演示缓存、原句核对、数字与日期校验、抽取和草拟 |
| [app/services](../app/services) | 组合规则与持久化、组织后台任务、按角色选择数据、执行已批准的动作 |
| [app/web](../app/web) | FastAPI 路由、Jinja 页面和浏览器 ES 模块。入口为 [app.js](../app/web/static/app.js) |
| [app/models.py](../app/models.py) · [app/db.py](../app/db.py) | SQLAlchemy 模型、SQLite 会话及稽查表保护触发器 |
| [examples](../examples) | 可重建的立项案例和随首次导入日平移的演示研究 |
| [tests](../tests) · [scripts](../scripts) | 单元和集成测试、演示验收与发布检查 |

## 模型与证据

[原句核对](../app/agent/quotes.py) 检查摘录是否能在来源文本中找到。[输出校验](../app/agent/guards.py) 比对编号、数字和日期。不同工作流对未通过核验的内容有不同处理，例如标注未核对、丢弃候选或回退到模板。原句存在并不保证结论成立。

[稽查问答](../app/services/ask.py) 先按研究可见性取事件，再按问题选取依据。`GET /api/ask` 通过 SSE 先发送候选事件，再发送可选模型回答。无模型时仍可核对事件。提问本身会留痕，请只用虚构编号和内容。

## 本地原型的边界

HTTP 服务使用单进程，任务状态保存在内存中，重启不会恢复进行中的任务。模拟 EDC、CTMS 和稽查记录同处一个 SQLite 数据库。回读验证的是本地状态。稽查表通过触发器限制普通更新和删除，数据库管理员、演示重置仍能改变或移除数据。系统没有接入医院身份认证、HIS、LIS 或真实申报平台。

## 怎么增加一条质控规则

1. 在 [test_qc.py](../tests/test_qc.py) 用固定日期构造命中、刚好不命中、数据缺失和已有 Query 四种输入。
2. 在 [workflow/qc.py](../app/workflow/qc.py) 定义规则编号、版本和触发逻辑。为每条发现保留来源、说明与可定位的对象。
3. 在 [services/qc.py](../app/services/qc.py) 检查来源是否随上下文传入，重复运行时是否会生成重复提案。新规则不需要改变审批角色。
4. 用 [test_web.py](../tests/test_web.py) 验证角色和写入边界，再运行 [演示验收脚本](../scripts/smoke_demo.py)。若基准案例的预期变化，说明新发现由什么证据支持。
