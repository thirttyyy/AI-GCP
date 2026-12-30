# 虚构演示数据

[图文演示](../docs/demo.md) · [本地运行](../deploy/DEPLOY.md) · [贡献指南](../CONTRIBUTING.md)

这里的研究、人员、记录与申请材料均为虚构，专为演示和自动化测试编写。请勿将示例表单、条款或规则阈值用于真实研究。

## 启动时导入的数据

| 文件 | 用途 |
| --- | --- |
| [users.json](seed/users.json) | 8 个演示身份，包括协调员、主要研究者、研究者、数据管理员、监查员、药物管理员、机构办和伦理秘书 |
| [studies.json](seed/studies.json) | 3 项处于不同阶段的研究和团队关系 |
| [subjects.json](seed/subjects.json) | 虚构受试者和访视 |
| [records.json](seed/records.json) | 检验、病程、不良事件等可用于核对的记录 |

[seed.py](../app/seed.py) 在新库首次启动时导入这些文件，默认将示例日期相对基准日平移。复现质控时请使用 `GCP-2026-001 / S007 / 访视 3` 这样的标识。需要固定日期时，在首次导入前设置 `SEED_SHIFT_TO_TODAY=false`。请使用独立演示库，避免影响已有进度。

## 立项案例 GT-417

[case.json](cases/gt417/case.json) 定义申请表、团队、9 份初始文件和 3 份补正材料。点击「载入这套材料」后，应用按上传文件的同一流程读取原件。表单目标例数 20 与方案中的 24 不同，这是有意设计的复核题。

原件已放在 [files](cases/gt417/files) 下。日常运行不需要重建。如果打算修改材料，请优先修改 [生成脚本](cases/gt417/make_files.py)，保留虚构标识，在独立的开发环境中生成 Word 和带文字层的 PDF。

```sh
python -m pip install python-docx playwright
python -m playwright install chromium
python examples/cases/gt417/make_files.py
```

生成操作会覆盖同名示例，请先确认工作区没有待保留的修改。不同字体、浏览器版本和文档时间戳可能造成字节差异。逐份检查可读性、提取正文、文档属性和外部链接，确认只包含虚构资料。更新清单后按 [贡献指南](../CONTRIBUTING.md) 运行测试和暂存区检查。

应用支持带文字层的 PDF、DOCX、TXT 和 Markdown，单份上限 10 MiB，提取文本上限 80,000 字符。当前没有 OCR，请勿使用扫描件测试原文抽取。
