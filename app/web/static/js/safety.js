import {
  F, IC, S, api, diffHtml, emptyCard, entryNote, esc, exportText, hm, linkRefs, md,
  openDialog, pstatus, toast,
} from './core.js';
import { watchJob } from './jobs.js';

/* ---------- AE / SAE 与 SAE 报告 ---------- */
const AESTATUS_PILL = {'待上报': 'pill-danger', '待判定': 'pill-warn', '已上报': 'pill-ok', '记录中': 'pill-muted', '已关闭': 'pill-muted'};
const CLOCK_CLS = {danger: 'st-danger', warn: 'st-warn', overdue: 'st-danger', done: 'st-ok', late: 'st-warn', none: 'st-muted'};
async function safetyTab(d) {
  const r = await api('/api/studies/' + encodeURIComponent(d.study.code) + '/safety');
  S.safety = r; S.entry = r.entry;
  const e = r.entry || {};
  const bar = e.allowed && e.can && r.subjects.length ? '<div class="entrybar card">' + entryNote(e) + '<button type="button" class="btn btn-sm" data-ent="ae-safety">记录 AE / SAE</button></div>' : '';
  const head = '<section class="card"><div class="card-h"><h2>SAE 报告怎么分工</h2><span class="side">字段分工由系统写死，不由模型决定</span></div>' +
    '<div class="split3"><div><b>事实字段</b><p>系统从 AE 页、病程、检验与用药记录预填，每项标注来源编号。CRC 核对时可修正报告类型与目前转归。</p></div>' +
    '<div><b>事件描述</b><p>启用模型后核对编号、数字、日期和原句。未配置模型或核对未通过时，使用结构化模板。CRC、PI 都可以修改，修改留痕。</p></div>' +
    '<div><b>医学判断</b><p>严重程度、与研究药物的关系、预期性、对研究药物的措施：只有主要研究者在签署环节填写，AI 不预填，CRC 不能填写。</p></div></div></section>';
  if (!r.aes.length) return bar + head + emptyCard('没有不良事件记录', e.allowed ? '体验环境：在访视弹窗或上面的按钮里记录 AE / SAE。' : '该研究目前没有不良事件记录。');
  const judge = a => a.severity ? esc([a.severity, a.causality, a.expectedness, a.action_taken].filter(Boolean).join(' · ')) : '<span class="muted">待研究者判断</span>';
  return bar + head + '<section class="card flush"><div class="tbl-box"><table class="tbl"><thead><tr><th>事件</th><th>受试者</th><th>发生</th><th>严重性</th><th>状态 / 时限</th><th>研究者判断</th><th>报告</th><th></th></tr></thead><tbody>' +
    r.aes.map(a => '<tr><td><b>' + esc(a.term) + '</b><span class="sub mono">' + esc(a.code) + (a.source && a.source !== 'EDC' ? ' · ' + esc(a.source) : '') + '</span></td>' +
      '<td class="nw code">' + esc(a.subject) + '</td><td class="nw mono">' + md(a.onset_on) + '</td>' +
      '<td>' + (a.serious ? '<span class="pill pill-danger">SAE</span><span class="sub">' + esc(a.serious_criteria) + '</span>' : '<span class="muted">非严重</span>') + '</td>' +
      '<td><span class="pill ' + (AESTATUS_PILL[a.status] || 'pill-muted') + '">' + esc(a.status) + '</span>' + (a.clock ? '<span class="sub ' + (CLOCK_CLS[a.clock.state] || '') + '">' + esc(a.clock.text) + '</span>' : '') + '</td>' +
      '<td style="font-size:13px">' + (a.serious ? judge(a) : '<span class="muted">' + esc([a.severity, a.causality].filter(Boolean).join(' · ') || '—') + '</span>') + '</td>' +
      '<td class="nw">' + (a.proposal ? '<a class="mono" href="#proposal/' + a.proposal.id + '">' + esc(a.proposal.code) + '</a> ' + pstatus(a.proposal.status) : '<span class="muted">—</span>') +
        (a.report ? '<span class="sub">' + esc(a.report.signed_by) + ' 签署 · ' + hm(a.report.signed_at) + '</span>' : '') + '</td>' +
      '<td class="nw">' + (a.can_draft ? '<div class="seg"><button type="button" class="btn btn-primary btn-sm" data-sae="' + a.id + '">' + (S.me.model_configured ? 'AI 草拟报告' : '生成报告模板') + '</button><button type="button" class="btn btn-sm" data-saeblank="' + a.id + '">空白模板</button></div>' : '') + '</td></tr>').join('') +
    '</tbody></table></div></section>' + (r.aes.some(a => a.report && a.report.susar) ? '<div class="notice warn">' + IC.warn + '<span>' + esc(r.aes.find(a => a.report && a.report.susar).report.susar) + '</span></div>' : '');
}
async function startSaeDraft(aeId, blank) {
  let r;
  try { r = await api('/api/aes/' + encodeURIComponent(aeId) + '/sae-draft' + (blank ? '?blank=true' : ''), {method: 'POST'}); }
  catch (err) { toast('无法开始：' + err.message); return; }
  if (r.proposal_id) { toast('这个事件已有进行中的报告提案'); location.hash = '#proposal/' + r.proposal_id; return; }
  watchJob(r.job, {running: blank ? '正在生成 SAE 报告空白模板' : '正在整理 SAE 报告', done: '报告草稿已生成', failed: '没有生成报告草稿',
    note: '事实字段由代码预填并标注来源；事件描述由模型起草并核对编号、数字、日期与原句；医学判断留给主要研究者。',
    onDone: job => { if (job.result.proposal_id) { toast('报告草稿已生成：先由 CRC 核对，再由 PI 判断并签名'); location.hash = '#proposal/' + job.result.proposal_id; } }});
}
const RELATED = ['肯定有关', '很可能有关', '可能有关'];
function susarText(f) { return f && RELATED.includes(f.causality) && f.expectedness === '非预期' ? '按研究者判断，本事件为疑似 SUSAR（可疑且非预期的严重不良反应），申办者须按快速报告时限向药监部门报告' : ''; }
function saeFields() {
  const out = {};
  document.querySelectorAll('[data-sf]').forEach(x => { if (!x.disabled && x.value) out[x.dataset.sf] = x.value; });
  return out;
}
function saeVersions(p) {
  const vs = [{stage: '初稿', by: p.model || 'AI', at: p.created_at, text: p.ai_text, fields: p.ai_fields || {}}].concat(p.versions || []);
  const label = k => ({report_type: '报告类型', outcome: '目前转归', severity: '严重程度', causality: '与研究药物的关系', expectedness: '预期性', action_taken: '对研究药物的措施'}[k] || k);
  return '<section class="card"><div class="card-h"><h2>版本</h2><span class="side">初稿 / CRC 核对版 / PI 签署版，逐版对比</span></div><ol class="versions">' +
    vs.map((v, i) => {
      const prev = i ? vs[i - 1] : null;
      const fchg = prev ? Object.keys(v.fields || {}).filter(k => (prev.fields || {})[k] !== v.fields[k]) : [];
      return '<li><div class="v-h"><b>' + esc(v.stage) + '</b><span class="muted">' + esc(v.by) + (v.role ? '（' + esc(v.role) + '）' : '') + ' · ' + hm(v.at) + '</span></div>' +
        (prev ? (v.text !== prev.text ? '<p class="diff">' + diffHtml(prev.text || '', v.text || '') + '</p>' : '<p class="muted" style="margin:4px 0">事件描述未修改</p>') : '<p class="ptext-ro">' + (v.text ? linkRefs(v.text) : '<span class="muted">（空白模板）</span>') + '</p>') +
        (fchg.length ? '<p style="margin:4px 0;font-size:13px">' + fchg.map(k => esc(label(k)) + '：' + esc((prev.fields || {})[k] || '—') + ' → <b>' + esc(v.fields[k]) + '</b>').join('；') + '</p>' : '') + '</li>';
    }).join('') + '</ol></section>';
}
function saeCard(p, x) {
  const st = p.current_stage, signing = p.can_act && st && st.kind === 'sign', fields = p.fields || {};
  const o = x.options || {judgement: [], editable: []};
  const sel = (f, enabled) => '<select data-sf="' + esc(f.key) + '"' + (enabled ? '' : ' disabled') + ' aria-label="' + esc(f.label) + '">' +
    '<option value="">' + (enabled ? '请选择' : '—') + '</option>' + f.options.map(v => '<option' + (fields[f.key] === v ? ' selected' : '') + '>' + esc(v) + '</option>').join('') + '</select>';
  const clock = x.clock ? '<div class="notice ' + (['danger', 'overdue'].includes(x.clock.state) ? 'danger' : x.clock.state === 'done' ? 'info' : 'warn') + '" style="margin-bottom:12px">' + (x.clock.state === 'done' ? IC.ok : IC.warn) + '<span>' + esc(x.clock.text) + (x.ae && x.ae.report_due_at && !x.ae.reported_at ? '（截止 ' + hm(x.ae.report_due_at) + '）' : '') + '</span></div>' : '';
  const facts = '<div class="tbl-box"><table class="tbl facts"><tbody>' + (x.facts || []).map(f => '<tr><td class="nw muted">' + esc(f.group) + '</td><td class="nw">' + esc(f.label) + '</td><td>' + esc(f.value) +
      (f.ref ? ' <button type="button" class="ref" data-ref="' + esc(f.ref) + '">[' + esc(f.ref) + ']</button>' : '') + '</td></tr>').join('') + '</tbody></table></div>' +
    ((x.drugs || []).length ? '<h3 class="label-h" style="margin:12px 0 4px">研究用药</h3><ul class="rows dense">' + x.drugs.map(g => '<li><button type="button" class="ref" data-ref="' + esc(g.ref) + '">[' + esc(g.ref) + ']</button><span>' + md(g.given_on) + (g.end_on ? ' ~ ' + md(g.end_on) : '') + ' ' + esc(g.cycle) + ' · ' + esc(g.drug) + ' ' + esc(g.dose) + ' ' + esc(g.route) + '</span></li>').join('') + '</ul>' : '') +
    ((x.labs || []).length ? '<h3 class="label-h" style="margin:12px 0 4px">相关检验（事件前 14 天起）</h3><ul class="rows dense">' + x.labs.map(l => '<li><button type="button" class="ref" data-ref="' + esc(l.ref) + '">[' + esc(l.ref) + ']</button><span>' + md(l.on) + ' ' + esc(l.item) + ' <b class="' + (l.abnormal ? 'err' : '') + '">' + esc(l.value) + '</b> <span class="muted">（' + esc(l.range) + '）</span></span></li>').join('') + '</ul>' : '');
  const editable = '<div class="form-grid" style="margin-top:12px">' + o.editable.map(f => F(f.label, sel(f, p.can_act))).join('') + '</div>';
  const judgement = '<div class="judge' + (signing ? ' on' : '') + '"><div class="card-h" style="margin-bottom:8px"><h3 class="label-h" style="margin:0">医学判断</h3><span class="side">' +
      (signing ? '请由你（主要研究者）逐项判断' : '由主要研究者在签署环节填写 · AI 不预填 · CRC 不能填写') + '</span></div>' +
    '<div class="form-grid">' + o.judgement.map(f => F(f.label, sel(f, signing))).join('') + '</div>' +
    '<div id="susar" class="notice warn" style="margin-top:10px"' + (susarText(fields) ? '' : ' hidden') + '>' + IC.warn + '<span>' + esc(susarText(fields)) + '</span></div></div>';
  const narrative = p.can_act
    ? '<h3 class="label-h" style="margin:14px 0 6px">事件描述' + (x.blank ? ' <span class="muted" style="font-weight:400">（空白模板：请按时间顺序填写）</span>' : x.template ? ' <span class="muted" style="font-weight:400">（模板叙述：AI 叙述未通过核对或模型不可用，请补充病程经过）</span>' : ' <span class="muted" style="font-weight:400">（AI 起草，已核对编号、数字、日期）</span>') + '</h3>' +
      '<label class="sr" for="ptext">事件描述</label><textarea id="ptext" class="ptext" rows="8" placeholder="受试者基本情况、研究用药与末次给药、事件经过、处理、获知时间、目前状况">' + esc(p.current_text) + '</textarea>' +
      '<div class="diffbox" id="pdiff"' + (p.human_text && p.human_text !== p.ai_text ? '' : ' hidden') + '><span class="label-h">与 AI 原文的差异</span><p id="pdiff-body">' + (p.human_text && p.human_text !== p.ai_text ? diffHtml(p.ai_text, p.current_text) : '') + '</p></div>' +
      '<div class="export"><span class="label-h">递交文本预览（内部编号换成来源名称）</span><p id="pexport">' + esc(p.export_preview) + '</p></div>' +
      '<div class="pact"><button type="button" class="btn btn-sign" data-pact="accept">' + (signing ? '判断并电子签名' : '核对无误，提交 PI 签署') + '</button>' +
        (x.blank ? '<button type="button" class="btn" data-saetpl="1">填入模板叙述</button>' : '<button type="button" class="btn" data-pact="restore">恢复 AI 原文</button>') +
        '<button type="button" class="btn btn-danger-text" data-pact="reject">拒绝</button></div>'
    : '<h3 class="label-h" style="margin:14px 0 6px">事件描述</h3><p class="ptext-ro">' + (p.current_text ? linkRefs(p.final ? p.final.text : p.current_text) : '<span class="muted">（空）</span>') + '</p>' +
      (p.final ? '<div class="export"><span class="label-h">已写入安全报告记录的文本</span><p>' + esc(p.final.export_text) + '</p></div>' : '') +
      (p.can_route ? '<div class="pact"><button type="button" class="btn btn-primary" data-pact="route">提交审批</button></div>' : '');
  const signed = x.report ? '<div class="notice info" style="margin-top:12px">' + IC.ok + '<span>' + esc(x.report.signed_by) + ' 于 ' + hm(x.report.signed_at) + ' 电子签名 · 内容哈希 <span class="mono">' + esc(String(x.report.content_hash).slice(0, 12)) + '…</span></span></div>' : '';
  return '<section class="card"><div class="card-h"><h2>SAE 报告 · ' + esc(x.ae ? x.ae.code : '') + '</h2><span class="side">' +
      (p.can_act ? '当前环节：' + esc(st.label) : st ? '等待 ' + esc(st.role_labels.join(' / ')) + ' 处理' : esc(p.status)) + '</span></div>' +
    clock + '<h3 class="label-h" style="margin:0 0 6px">事实字段 <span class="muted" style="font-weight:400">（系统预填，点编号查看来源）</span></h3>' + facts + editable + judgement + narrative + signed + '</section>' + saeVersions(p);
}
function saeAcceptDialog(p, st, text) {
  const f = saeFields(), x = p.extra || {}, signing = st.kind === 'sign';
  const o = (x.options || {}).judgement || [];
  if (!text) { toast('事件描述不能为空'); return; }
  if (signing) {
    const lack = o.filter(j => !f[j.key]).map(j => j.label);
    if (lack.length) { toast('签署前请填写：' + lack.join('、')); return; }
  }
  S.pendingFields = f;
  const susar = susarText(Object.assign({}, p.fields, f));
  openDialog('<h2 id="dlg-title">' + (signing ? 'SAE 报告：医学判断并电子签名' : 'SAE 报告：核对并提交') + '</h2>' +
    '<p class="muted">环节：' + esc(st.label) + ' · 你的身份：' + esc(S.me.user.name) + '（' + esc(S.me.user.role_name) + '）</p>' +
    '<div class="sigmeaning"><b>签名含义</b><br>' + esc(st.meaning) + '</div>' +
    (signing ? '<dl class="dl">' + o.map(j => '<dt>' + esc(j.label) + '</dt><dd><b>' + esc(f[j.key]) + '</b></dd>').join('') + '</dl>' : '<p>提交后由主要研究者填写医学判断并签名。</p>') +
    (susar ? '<div class="notice warn">' + IC.warn + '<span>' + esc(susar) + '</span></div>' : '') +
    '<span class="label-h">事件描述（递交文本）</span><blockquote>' + esc(exportText(text, p.ref_labels || {})) + '</blockquote>' +
    (text !== p.ai_text ? '<p class="muted" style="font-size:12px">你修改了 AI 原文，修改会作为独立的稽查事件保存，并保留为本环节的版本。</p>' : '') +
    '<label class="ack"><input type="checkbox" id="ack"> 我已阅读并确认以上签名含义</label>' +
    '<div class="dlg-f"><button type="button" class="btn" data-dlg="cancel">取消</button><button type="button" class="btn btn-sign" data-dlg="accept" disabled>以电子签名确认</button></div>');
}

export { saeAcceptDialog, saeCard, saeFields, safetyTab, startSaeDraft, susarText };
