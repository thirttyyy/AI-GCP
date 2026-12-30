import { $view, S, esc } from './core.js';

/* ---------- 使用指南 ---------- */
const GUIDE = [
  {title: '路线一 · 完整示例案例：从立项到 SAE 报告', intro: '用内置的虚构案例 GT-417（肝细胞癌 II 期）走完研究创建与启动，再用已在实施的 AB-101 研究演示访视质控、Query、SAE 报告和稽查问答。全程约 30 分钟。',
    steps: [
      ['王CRC', 'u-wang-crc', '#new-study', '新建立项申请，载入示例案例', '右侧「示例案例」→ 载入这套材料（9 份）→ 提交立项申请。AI 抽取关键要素、做规则核查与伦理要点预检，还会从方案整理访视计划草稿。'],
      ['张机构办', 'u-zhang-office', '#todo', '审阅受理提案并电子签名', '待办里打开「立项受理」提案：看规则发现、伦理要点（原句已核对）、AI 起草的形式审查意见，可修改后受理。系统在 CTMS 创建研究并回读核验。'],
      ['王CRC', 'u-wang-crc', '#studies', '补正材料、AI 复审', '打开新研究 → 下一步「补正材料」：载入 Sub-I GCP 证书、知情同意书 v1.1、人遗材料 → 运行 AI 重新预审，门禁随之变绿。'],
      ['张机构办 / 孙伦理秘书', 'u-zhang-office', '#studies', '科学性审查、伦理、合同、人遗、启动会', '机构办记录科学性审查与立项批准；王CRC 提交伦理；孙伦理秘书记录伦理意见；机构办记录合同与人遗，最后启动会 → 研究进入「实施中」。'],
      ['王CRC', 'u-wang-crc', '#study/GCP-2026-001/visits', '访视后 AI 质控', 'AB-101 研究 → 访视与 eCRF → S007 访视 3 点「AI 质控」：规则发现超窗的心电图、未判定的 ALT 升高；模型从病程抽出「头痛」并核对原句，生成 Query 草稿提案。'],
      ['王CRC', 'u-wang-crc', '#proposals', 'CRC 审阅质控发现', '提案中心打开质控提案：核对规则发现与原句，必要时修改 Query 草稿，确认发现成立后提交 DM / CRA。'],
      ['赵DM', 'u-zhao-dm', '#todo', 'DM 签发 Query', '待办里打开同一条提案签发：系统在 EDC 发出新 Query 并回读核验；研究中心回复时 CRC 还可以让 AI 草拟回复。'],
      ['王CRC', 'u-wang-crc', '#study/GCP-2026-001/safety', 'AI 草拟 SAE 报告', 'AE / SAE → SAE-001 肺炎「AI 草拟报告」：事实字段带来源编号，叙述核对过数字与日期。CRC 核对后提交。'],
      ['李PI', 'u-li-pi', '#todo', 'PI 医学判断并电子签名', '打开 SAE 报告提案：填写严重程度、因果关系、预期性、措施（AI 不预填），电子签名后写入安全报告记录，三份版本可逐版对比。'],
      ['张机构办', 'u-zhang-office', '#audit', '稽查问答', '质控与稽查 → 问「SAE-001 的报告是谁签署的？」：回答只引用轨迹事件编号，点编号跳到原始事件。']]},
  {title: '路线二 · 用自制的虚构材料试一试', intro: '请仅上传虚构方案和知情同意书。启用模型后，正文会发送给配置的服务。',
    steps: [
      ['王CRC 或 李PI', 'u-wang-crc', '#new-study', '上传方案，让 AI 起草申请表', '拖入方案（PDF / Word），点文件行上的「用它起草申请表」：研究名称、申办方、方案编号、版本、例数由规则取，取不到的由模型取，每个值都附原文。核对后补齐科室、PI、研究者名单。'],
      ['同上', 'u-wang-crc', '#new-study', '上传其余材料并提交', '知情同意书、研究者手册、批件、保险、CRF 样稿、研究者简历与 GCP 证书。缺方案或知情同意书会被判为阻断项。提交后看 AI 预审：规则核查、关键要素、伦理 8 要点、访视计划草稿。'],
      ['张机构办', 'u-zhang-office', '#todo', '受理（或退回）', '有阻断项只能退回；受理后研究进入「立项中」。'],
      ['王CRC', 'u-wang-crc', '#studies', '核对并确认访视计划', '研究页 → 访视与 eCRF：AI 从方案「访视安排」整理的草稿，每行原句可展开核对；修改后确认。'],
      ['各角色', 'u-zhang-office', '#studies', '推进启动直到「实施中」', '与路线一相同：科学性审查、伦理、合同、（人遗）、启动会。'],
      ['王CRC / 李PI', 'u-wang-crc', '#studies', '体验环境手工录入，再用 AI 质控与 SAE 报告', '登记受试者 → 在访视弹窗里记录访视、录入检验（例如 ALT 超过 2 倍上限且不判定临床意义）、录入病程（写一句症状）→ AI 质控。记录一个 SAE → AI 草拟报告 → PI 签署。']]}
];
async function vGuide() {
  const who = id => (S.users.find(u => u.id === id) || {}).short || id;
  $view.innerHTML = '<div class="pagehead"><div style="max-width:780px"><h1>使用指南</h1><p>以下路线使用虚构数据。每一步都可切换身份，切换和审批都会留下记录。完整的提取、草拟与问答功能需要配置模型。</p></div></div>' +
    (!S.me.model_configured ? '<section class="card"><div class="card-h"><h2>无需密钥，试一次访视质控</h2></div>' +
      '<p>选择王CRC，在 <a href="#study/GCP-2026-001/visits">访视与 eCRF</a> 找到 S007 的访视 3，点击「规则质控」。打开检查超窗提案，核对心电图日期后提交。切换到赵DM，在待办里签发，再去 <a href="#audit">质控与稽查</a> 看记录。</p>' +
      '<p class="muted">当前草稿来自本地模板，病程抽取与模型问答未启用。签发只更新演示库。</p></section>' : '') +
    GUIDE.map((g, gi) => '<section class="card guide"><div class="card-h"><h2>' + esc(g.title) + '</h2></div><p class="muted" style="margin:0 0 12px">' + esc(g.intro) + '</p><ol class="gsteps">' +
      g.steps.map((st, i) => '<li><div class="g-n">' + (i + 1) + '</div><div class="g-b"><b>' + esc(st[3]) + '</b><span class="pill pill-muted">' + esc(st[0]) + '</span><p>' + esc(st[4]) + '</p></div>' +
        '<button type="button" class="btn btn-sm" data-guide="' + gi + ':' + i + '">切换到 ' + esc(who(st[1])) + ' 并打开</button></li>').join('') + '</ol></section>').join('') +
    '<section class="card"><div class="card-h"><h2>AI 能做到什么程度</h2></div><div class="split3">' +
      '<div><b>AI 自动完成（只读、留痕）</b><p>读取文件与记录；规则核查；关键要素与访视计划抽取（原句核对）；伦理要点预检；访视质控；稽查检索。</p></div>' +
      '<div><b>AI 起草，人审批后写入</b><p>形式审查意见、Query 草稿与回复、SAE 报告事实与叙述。审批链按动作类型写死，最后一个环节批准后系统以批准人的名义写入并回读核验。</p></div>' +
      '<div><b>AI 不碰</b><p>受理与审查结论、临床意义判定、严重程度 / 因果关系 / 预期性、伦理意见、签名。AI 服务账号不在任何审批角色里。</p></div></div></section>';
}

export { GUIDE, vGuide };
