"""智能体内核（移植自 allMessAI）。

边界：本包不导入 app.db / app.models，不读写数据库。需要留痕时由调用方传入 recorder 回调。
可导入的只有纯模块：app.roles（角色代码）以及 llm_client 里的 app.config（模型端点配置）。

模块：
- llm_base    错误类型、用量统计、调用记录、JSON 解析（纯 Python）
- llm_client  OpenAI 兼容端点客户端（httpx）：只接受正常结束的回答、重试、备用模型、并发闸门
- textutil    文本规范化、逐字匹配、数字提取
- guards      引用编号守卫、数字守卫、日期守卫、流式输出时的分段核对
- quotes      模型给出的原句必须能在源文本中逐字找到
- steps       "服务排步、模型只写"：证据核验 / 反证核验 / 处置建议 → 综合
"""
