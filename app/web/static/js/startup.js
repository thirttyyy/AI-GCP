import { fileRow, fmtSize } from './application.js';
import {
  $dlg, IC, S, api, bar, closeDialog, esc, hm, linkRefs, md, openDialog, render,
  renderHeader, roleText, toast, ymd,
} from './core.js';
import { watchJob } from './jobs.js';

/* ---------- 研究创建与启动 ---------- */
const SEV_PILL = {'阻断': 'pill-danger', '需补正': 'pill-warn', '提示': 'pill-muted'};
const ETH_PILL = {'充分': 'pill-ok', '不适用': 'pill-muted', '不充分': 'pill-warn', '缺失': 'pill-danger', '待核对': 'pill-warn', '未判断': 'pill-muted'};
const LINE_STATE = {done: ['st-ok', '已完成'], active: ['st-accent', '进行中'], waiting: ['st-muted', '未开始']};
const SACT = {
  'sci.pass': ['记录科学性审查通过', '科学性审查的结论由学术委员会 / 专家作出，这里由你在 CTMS 中记录结论。', '记录通过'],
  'startup.approve': ['批准立项', '立项材料与科学性审查均已通过。批准以你的身份记录在 CTMS，AI 不参与。', '批准立项'],
  'ethics.submit': ['提交伦理审查', '把方案、知情同意书等材料提交伦理委员会。提交由研究团队完成，AI 不代为提交。', '提交'],
  'ethics.record': ['记录伦理审查意见', '审查意见由伦理委员会作出，伦理秘书负责如实记录。', '记录意见'],
  'contract.sign': ['记录合同签署', '合同已由双方签署。记录后合同状态改为生效。', '记录签署'],
  'hgr.file': ['记录人类遗传资源备案完成', '备案回执已取得。记录后人遗门禁变为通过。', '记录备案'],
  'kickoff.done': ['启动会完成，研究进入实施', '确认启动会已召开、授权分工表与培训记录已归档。研究将进入「实施中」，可以开始筛选受试者。', '确认进入实施']
};

function flowSteps(f) {
  const log = f.log || {}, ln = {};
  f.lines.forEach(l => { ln[l.key] = l; });
  const ok = l => l && l.status === 'done';
  const acc = log.accepted && log.accepted.on;
  return [
    ['立项申请', true, f.application.applied_on],
    ['AI 预审', !!f.prereview, f.prereview && f.prereview.on],
    ['机构办受理', !!acc, acc],
    ['补正材料', !!acc && ln.approval && ln.approval.steps[1].done, null],
    ['科学性审查', !!(log.sci && log.sci.on), log.sci && log.sci.on],
    ['伦理批件', ok(ln.ethics), log.ethics && log.ethics.decided_on],
    ['合同' + (ln.hgr ? ' / 人遗' : ''), ok(ln.contract) && (!ln.hgr || ok(ln.hgr)), log.contract && log.contract.signed_on],
    ['批准立项', !!(log.approved && log.approved.on), log.approved && log.approved.on],
    ['启动会 · 实施', !!log.kickoff, log.kickoff && log.kickoff.on]
  ];
}
function startupCards(d, f) {
  const out = [], code = d.study.code, log = f.log || {};
  if (f.stage === '待受理') {
    out.push('<div class="notice info">' + IC.pending + '<span>立项申请 ' + esc(f.application.application_no || code) + ' 已由 ' + esc(f.application.applied_by) + ' 于 ' + md(f.application.applied_on) +
      ' 提交，AI 预审已完成，等待机构办形式审查并受理。' + (f.proposal ? ' <a href="#proposal/' + f.proposal.id + '">查看受理提案 ' + esc(f.proposal.code) + '（' + esc(f.proposal.status) + '）</a>' : '') + '</span></div>');
  } else if (f.stage === '已退回') {
    const r = log.returned || {};
    out.push('<div class="notice warn">' + IC.warn + '<span>申请已于 ' + md(r.on) + ' 被 ' + esc(r.by) + ' 退回：' + esc(r.reason || '') + '。补正后请重新提交立项申请。</span></div>');
  }
  const steps = flowSteps(f), cur = steps.findIndex(x => !x[1]);
  const clock = f.clock, ko = log.kickoff;
  const days = (a, b) => Math.round((new Date(b) - new Date(a)) / 86400000);
  const sideText = clock && ko ? '受理 ' + md(clock.accepted_on) + ' → 启动 ' + md(ko.on) + ' · 用时 ' + days(clock.accepted_on, ko.on) + ' 天（时限 ' + clock.target_weeks + ' 周）'
    : clock ? '受理 ' + md(clock.accepted_on) + ' · ' + clock.target_weeks + ' 周时限 ' + md(clock.deadline) + ' · ' + (clock.days_left >= 0 ? '剩 ' + clock.days_left + ' 天' : '已超 ' + (-clock.days_left) + ' 天')
    : 'AI 只做核查与起草，每一步由对应角色确认';
  out.push('<section class="card"><div class="card-h"><h2>研究创建与启动</h2><span class="side">' + sideText + '</span></div>' +
    '<ol class="flow">' + steps.map((x, i) => '<li class="' + (x[1] ? 'done' : i === cur ? 'current' : '') + '">' + (x[1] ? IC.ok : '<span class="fdot"></span>') +
      '<span>' + esc(x[0]) + '</span>' + (x[2] ? '<span class="fdate">' + md(x[2]) + '</span>' : '') + '</li>').join('') + '</ol>' +
    (f.stage === '立项中' || log.kickoff ? '<div class="lines">' + f.lines.map(l => {
      const [cls, txt] = LINE_STATE[l.status] || ['st-muted', l.status];
      return '<div class="line"><div class="line-h"><b>' + esc(l.label) + '</b><span class="st ' + cls + '">' + txt + '</span></div>' + bar(l.progress, 100) +
        '<ul class="line-steps">' + l.steps.map(x => '<li class="' + (x.done ? 'done' : '') + '">' + (x.done ? IC.ok : '<span class="fdot"></span>') + esc(x.label) +
          (x.date ? ' <span class="fdate">' + md(x.date) + '</span>' : '') + '</li>').join('') + '</ul></div>';
    }).join('') + '</div>' : '') + '</section>');
  if (f.stage === '立项中') out.push(nextActionsCard(f));
  if (log.accepted && log.accepted.note) {
    out.push('<section class="card"><div class="card-h"><h2>形式审查意见</h2><span class="side">' + esc(log.accepted.by) + ' · ' + md(log.accepted.on) + ' 受理 · AI 起草、人工确认</span></div>' +
      '<p class="lead">' + esc(log.accepted.note) + '</p></section>');
  }
  return out;
}
function nextActionsCard(f) {
  const mine = f.next_actions.filter(a => a.mine), others = f.next_actions.filter(a => !a.mine);
  const why = a => a.blocked_by.length ? '<span class="sub">先完成：' + esc(a.blocked_by.join('、')) + '</span>' : (a.hint ? '<span class="sub">' + esc(a.hint) + '</span>' : '');
  const rows = mine.map(a => '<li><div style="flex:1;min-width:0"><b>' + esc(a.label) + '</b>' + why(a) + '</div>' +
    '<button type="button" class="btn btn-sm' + (a.enabled && a.suggested ? ' btn-primary' : '') + '" data-sact="' + esc(a.key) + '"' + (a.enabled ? '' : ' disabled') + '>' +
    (a.key === 'prereview.run' ? '运行' : a.key === 'materials.add' || a.key === 'params.update' ? '去补正' : '去处理') + '</button></li>').join('');
  const wait = others.filter(a => a.enabled).map(a => '<li><span class="pill pill-muted" style="min-width:64px;justify-content:center">' + esc(roleText(a.roles)) + '</span><div style="flex:1;min-width:0">' + esc(a.label) + why(a) + '</div></li>').join('');
  return '<section class="card"><div class="card-h"><h2>下一步</h2><span class="side">由门禁规则计算；按钮只对有权限的角色出现</span></div>' +
    (rows ? '<ul class="rows next">' + rows + '</ul>' : '<p class="muted" style="margin:0">当前身份在这一阶段没有需要做的事。</p>') +
    (wait ? '<h3 class="label-h" style="margin:14px 0 6px">其他角色</h3><ul class="rows">' + wait + '</ul>' : '') + '</section>';
}
function quoteBlock(q, docRef, folded) {
  const link = q.verified && docRef ? ' <button type="button" class="btn-link" data-doc="' + esc(String(docRef).replace('D#', '')) + '" data-hl="' + esc(q.text) + '">在原文中查看</button>' : '';
  const head = '<span class="' + (q.verified ? 'st-ok' : 'st-danger') + '" style="font-size:12px">' + esc(q.label) + '</span>';
  if (folded) return '<details class="quote ok"><summary>' + IC.ok + head + ' · 展开原句</summary><blockquote>' + esc(q.text) + '</blockquote>' + link + '</details>';
  return '<div class="quote ' + (q.verified ? 'ok' : 'bad') + '">' + (q.verified ? IC.ok : IC.missing) + '<div style="flex:1;min-width:0">' + head + link +
    '<blockquote>' + esc(q.text) + '</blockquote></div></div>';
}
function ethicsList(items, docRef) {
  return '<ul class="eth">' + items.map(it => {
    const q = it.quote;
    return '<li><span class="pill ' + (ETH_PILL[it.status] || 'pill-muted') + '">' + esc(it.status) + '</span><div style="flex:1;min-width:0">' +
      '<b>' + esc(it.id) + ' ' + esc(it.label) + '</b> <span class="muted" style="font-size:12px">' + esc(it.question) + '</span>' +
      (it.note ? '<p>' + linkRefs(it.note) + '</p>' : '') +
      (q && q.text ? quoteBlock(q, docRef, q.verified && ['充分', '不适用'].includes(it.status)) : '') + '</div></li>';
  }).join('') + '</ul>';
}
function elementsSection(pre) {
  const rows = pre.elements || [];
  if (!rows.length) return '';
  const cell = x => x.value == null || x.value === '' ? '<span class="muted">未取到</span>'
    : '<b>' + esc(x.value) + '</b> <span class="by by-' + esc(x.by || '录入') + '">' + esc(x.by || '录入') + '</span>';
  return '<h3 class="label-h" style="margin:16px 0 6px">关键要素 <span class="muted" style="font-weight:400">（规则核查使用的值；规则优先，缺失的由模型抽取并核对原句' +
      (pre.extract_error ? '；模型抽取未完成：' + esc(pre.extract_error) : '') + '）</span></h3>' +
    '<div class="tbl-box"><table class="tbl elems"><tbody>' + rows.map(r => '<tr><td class="nw"><button type="button" class="ref" data-ref="' + esc(r.ref) + '">[' + esc(r.ref) + ']</button> ' + esc(r.kind) +
      '<span class="sub">' + esc(r.title) + '</span></td><td>' + (r.no_text ? '<span class="muted">没有文字层，无法抽取</span>' : r.fields.map(x => '<span class="el">' + esc(x.label) + '：' + cell(x) + '</span>').join('')) +
      (r.problems.length ? '<span class="sub err">' + esc(r.problems.join('；')) + '</span>' : '') + '</td></tr>').join('') + '</tbody></table></div>';
}
function prereviewCard(pre, opt) {
  const f = opt.flow, canRun = f && f.can_prereview && f.stage === '立项中';
  const runBtn = canRun ? '<button type="button" class="btn btn-sm" data-sact="prereview.run">' + (pre ? 'AI 重新预审' : '运行 AI 预审') + '</button>' : '';
  if (!pre) return '<section class="card"><div class="card-h"><h2>AI 预审</h2>' + runBtn + '</div><p class="muted" style="margin:0">还没有做过 AI 预审：规则核查参数、材料、版本、资质与时效，模型按 8 项伦理要点预检知情同意书并逐字核对原文。</p></section>';
  const icfGate = f ? (f.gates.find(g => g.key === 'icf') || {}) : {};
  const fs = pre.rules || [];
  const nOpen = (pre.ethics || []).filter(it => ['不充分', '缺失', '待核对', '未判断'].includes(it.status)).length;
  const body =
    (icfGate.stale ? '<div class="notice warn" style="margin-bottom:12px">' + IC.warn + '<span>知情同意书已更新（当前预审针对 ' + esc(pre.icf_version || '旧版本') + '），建议重新预审。</span></div>' : '') +
    '<h3 class="label-h" style="margin-bottom:6px">规则核查 <span class="muted" style="font-weight:400">（代码执行，不经过模型）</span></h3>' +
    (fs.length ? '<ul class="findings">' + fs.map(x => '<li><span class="pill ' + (SEV_PILL[x.severity] || 'pill-muted') + '">' + esc(x.severity) + '</span><div style="flex:1;min-width:0"><b>' + esc(x.title) + '</b> <span class="mono muted" style="font-size:11px">' + esc(x.rule) + '</span>' +
      '<p>' + esc(x.detail) + '</p>' + (x.fix ? '<p class="muted">建议：' + esc(x.fix) + '</p>' : '') + '</div></li>').join('') + '</ul>'
      : '<p class="muted" style="margin:0 0 4px">参数、材料、版本、资质、时效均未发现问题。</p>') +
    elementsSection(pre) +
    (pre.schedule ? '<h3 class="label-h" style="margin:16px 0 6px">访视计划草稿 <span class="muted" style="font-weight:400">（模型从方案整理，原句逐字核对）</span></h3><p style="margin:0">' +
      (pre.schedule.error && !pre.schedule.rows ? '<span class="muted">' + esc(pre.schedule.error) + '</span>' : 'AI 整理出 ' + pre.schedule.visits + ' 个访视（依据方案中 ' + pre.schedule.rows + ' 行原文），须由研究团队核对确认后才生效。') +
      (opt.code ? ' <a href="#study/' + encodeURIComponent(opt.code) + '/visits">去核对</a>' : '') + '</p>' : '') +
    '<h3 class="label-h" style="margin:16px 0 6px">伦理要点预检 <span class="muted" style="font-weight:400">（模型 ' + esc(pre.model || '—') + ' · 知情同意书 ' + esc(pre.icf_version || '—') +
      (pre.ethics && pre.ethics.length ? ' · 需关注 ' + nOpen + ' / ' + pre.ethics.length : '') + '）</span></h3>' +
    (pre.ethics_error ? '<div class="notice warn">' + IC.warn + '<span>伦理要点预检没有完成：' + esc(pre.ethics_error) + '。本次只有规则核查结果，可以稍后重新预审。</span></div>' : '') +
    (pre.ethics_skipped ? '<p class="muted" style="margin:0">' + esc(pre.ethics_skipped) + '</p>' : '') +
    (pre.summary ? '<p class="lead" style="margin-bottom:10px">' + linkRefs(pre.summary) + '</p>' : '') +
    (pre.ethics && pre.ethics.length ? ethicsList(pre.ethics, pre.icf_id ? 'D#' + pre.icf_id : null) : '') +
    ((pre.ethics_problems || []).length ? '<div class="notice warn" style="margin-top:12px">' + IC.warn + '<div><b>守卫提示</b><br>' + pre.ethics_problems.map(esc).join('<br>') + '</div></div>' : '') +
    '<p class="muted" style="margin:12px 0 0;font-size:12px">预检结论只是建议：判为「充分」必须附上能逐字核对的原文，否则改为「待核对」交给人看。伦理审查意见由伦理委员会作出。</p>';
  const side = hm(pre.at) + ' · ' + esc(pre.by) + ' 发起';
  if (opt.collapsed) return '<details class="card fold"><summary class="card-h"><h2>AI 预审报告</h2><span class="side">' + side + ' · 规则 ' + fs.length + ' 项 · 伦理要点需关注 ' + nOpen + ' 项 · 展开</span></summary>' + body + '</details>';
  return '<section class="card"><div class="card-h"><h2>AI 预审报告</h2><span class="side" style="display:inline-flex;gap:10px;align-items:center">' + side + runBtn + '</span></div>' + body + '</section>';
}

/* 启动推进的弹窗 */
function startupDialog(key) {
  const f = S.flow;
  if (key === 'prereview.run') { runPrereview(); return; }
  if (key === 'materials.add') {
    S.sup = {files: [], study: S.study.code, saved: new Set(), saving: false};
    openDialog('<h2 id="dlg-title">补正材料</h2><p class="muted">上传补正文件，AI 会提取文字和关键要素。新版方案或知情同意书会替代旧版；提交后门禁按规则重新计算，知情同意书更新后建议重新预审。</p>' +
      '<label class="drop small"><input type="file" id="supfiles" multiple accept=".pdf,.docx,.txt,.md"><b>选择文件</b>或拖到这里</label>' +
      '<ul class="flist" id="suplist"></ul><p class="err" role="alert" id="superror" hidden></p>' +
      (f.supplements.length ? '<div class="casefiles"><span class="label-h">示例案例里准备好的补正文件</span>' + f.supplements.map(x =>
        '<button type="button" class="btn btn-sm" data-casefile="' + esc(x.key) + '">' + esc(x.file) + '<span class="muted">（' + esc(x.fixes) + '）</span></button>').join('') + '</div>' : '') +
      '<label class="label-h" for="snote" style="display:block;margin-top:12px">说明（可选）</label><input type="text" id="snote" maxlength="200">' +
      '<div class="dlg-f"><button type="button" class="btn" data-dlg="cancel">取消</button><button type="button" class="btn btn-primary" data-dlg="material" disabled>提交补正</button></div>');
    return;
  }
  if (key === 'params.update') {
    openDialog('<h2 id="dlg-title">修正立项参数</h2><p class="muted">修改会记录原值与新值。</p>' +
      '<label class="label-h" for="ptarget">目标例数</label><input type="text" id="ptarget" inputmode="numeric" value="' + esc(S.study.target) + '">' +
      '<label class="label-h" for="pver" style="display:block;margin-top:10px">方案版本</label><input type="text" id="pver" value="' + esc(S.study.protocol_version) + '">' +
      '<div class="dlg-f"><button type="button" class="btn" data-dlg="cancel">取消</button><button type="button" class="btn btn-primary" data-dlg="params">保存</button></div>');
    return;
  }
  const [title, body, ok] = SACT[key] || [key, '', '确认'];
  openDialog('<h2 id="dlg-title">' + esc(title) + '</h2><p class="muted">' + esc(body) + '</p>' +
    (key === 'ethics.record' ? '<fieldset class="opts">' + f.ethics_decisions.map((x, i) => '<label><input type="radio" name="dec" value="' + esc(x) + '"' + (i === 0 ? ' checked' : '') + '><span>' + esc(x) + '</span></label>').join('') + '</fieldset>' : '') +
    '<p class="muted" style="font-size:12px">仅限人工：以 ' + esc(S.me.user.name) + '（' + esc(S.me.user.role_name) + '）的身份记录，并写入稽查轨迹。</p>' +
    '<label class="label-h" for="snote">' + (key === 'ethics.record' ? '审查意见摘要（可选）' : '备注（可选）') + '</label><input type="text" id="snote" maxlength="200">' +
    '<div class="dlg-f"><button type="button" class="btn" data-dlg="cancel">取消</button><button type="button" class="btn btn-sign" data-dlg="sact" data-key="' + esc(key) + '">' + esc(ok) + '</button></div>');
}
async function startupPost(path, body, okMsg) {
  try {
    const r = await api('/api/studies/' + encodeURIComponent(S.study.code) + path, {method: 'POST', body});
    closeDialog();
    toast(okMsg(r));
    S.me = await api('/api/me'); renderHeader();
    render(true);
  } catch (err) { toast('操作失败：' + err.message); }
}
async function runPrereview() {
  let r;
  try { r = await api('/api/studies/' + encodeURIComponent(S.study.code) + '/prereview', {method: 'POST'}); }
  catch (err) { toast('无法开始：' + err.message); return; }
  watchJob(r.job, {running: 'AI 正在重新预审 ' + S.study.short_title, done: '预审完成，门禁已更新', failed: '预审没有完成',
    note: '规则核查不经过模型；伦理要点由模型预检，原文逐字核对。结果只是建议。', onDone: () => render(true)});
}

/* 文件正文 */
async function openDoc(id, hl) {
  let d;
  try { d = await api('/api/documents/' + encodeURIComponent(id)); }
  catch (err) { toast('无法打开：' + err.message); return; }
  S.doc = d;
  let body = esc(d.content || (d.file ? '（' + (d.file.note || '没有提取到文字') + '）' : '（这份历史文件没有电子正文）'));
  if (hl) {
    const h = esc(hl), i = body.indexOf(h);
    if (i >= 0) body = body.slice(0, i) + '<mark>' + h + '</mark>' + body.slice(i + h.length);
  }
  const els = d.elements || [];
  openDialog('<h2 id="dlg-title">' + esc(d.kind) + (d.version ? ' ' + esc(d.version) : '') + ' <span class="mono muted" style="font-size:13px">' + esc(d.ref) + '</span></h2>' +
    '<p class="muted">' + esc(d.title) + ' · ' + esc(d.status) + ' · ' + ymd(d.effective_on) + (d.uploaded_by ? ' · ' + esc(d.uploaded_by) + ' 提交' : '') + '</p>' +
    (d.file ? '<p class="fileinfo">原件 <a href="/api/documents/' + d.id + '/file" download>' + esc(d.file.name) + '</a> · ' + fmtSize(d.file.size) +
      (d.file.pages ? ' · ' + d.file.pages + ' 页' : '') + ' · SHA-256 <span class="mono">' + esc(String(d.file.sha256).slice(0, 12)) + '…</span>' +
      (d.file.note ? '<span class="sub">' + esc(d.file.note) + '</span>' : '') + '</p>' : '<p class="fileinfo muted">历史数据，没有原件</p>') +
    (els.length ? '<div class="elements"><span class="label-h">关键要素</span><table class="tbl"><tbody>' + els.map(e =>
      '<tr><td class="nw">' + esc(e.label) + '</td><td>' + (d.can_edit ? '<input type="text" data-meta="' + esc(e.key) + '" value="' + esc(e.value == null ? '' : e.value) + '">' : '<b>' + esc(e.value == null ? '—' : e.value) + '</b>') + '</td>' +
      '<td class="nw">' + (e.by ? '<span class="by by-' + esc(e.by) + '">' + esc(e.by) + '</span>' : '<span class="muted">未取到</span>') + '</td>' +
      '<td>' + (e.quote ? '<button type="button" class="btn-link" data-hlq="' + esc(e.quote) + '">' + esc(e.quote.length > 40 ? e.quote.slice(0, 40) + '…' : e.quote) + '</button>' : '') + '</td></tr>').join('') +
      '</tbody></table>' + (d.can_edit ? '<div class="metaf"><input type="text" id="metanote" maxlength="200" placeholder="修正说明（可选）"><button type="button" class="btn btn-sm" data-dlg="meta">保存修正</button></div>' : '') + '</div>' : '') +
    '<div class="doc" id="docbody">' + body + '</div><div class="dlg-f"><button type="button" class="btn" data-dlg="cancel">关闭</button></div>');
  const m = $dlg.querySelector('mark'); if (m) m.scrollIntoView({block: 'center'});
}
function highlightInDoc(q) {
  const box = document.getElementById('docbody'); if (!box || !S.doc) return;
  let body = esc(S.doc.content || '');
  const h = esc(q), i = body.indexOf(h);
  if (i >= 0) body = body.slice(0, i) + '<mark>' + h + '</mark>' + body.slice(i + h.length);
  box.innerHTML = body;
  const m = box.querySelector('mark'); if (m) m.scrollIntoView({block: 'center'});
}

/* 新建立项申请：上传文件或载入示例案例 */

function renderSup() {
  const box = document.getElementById('suplist');
  if (!box || !$dlg.open) return;
  const {files, saving} = S.sup;
  const pending = files.some(u => u.pending);
  const submit = $dlg.querySelector('[data-dlg="material"]');
  submit.disabled = saving || pending || !files.length || files.some(u => u.error);
  submit.textContent = saving ? '正在提交…' : pending ? '材料载入中…' : '提交补正';
  $dlg.querySelectorAll('[data-casefile]').forEach(btn => {
    btn.disabled = saving || S.sup.saved.has(btn.dataset.casefile) || files.some(u => u.caseKey === btn.dataset.casefile);
  });
  $dlg.querySelector('#supfiles').disabled = saving;
  $dlg.querySelector('#snote').disabled = saving;
  $dlg.querySelector('[data-dlg="cancel"]').disabled = saving;
  box.inert = saving;
  box.innerHTML = files.map((u, i) => fileRow(u, i, {team: S.flow.team_names, removable: true})).join('');
}

async function loadSupplement(btn) {
  const form = S.sup, caseKey = btn.dataset.casefile;
  if (form.saving || form.saved.has(caseKey) || form.files.some(u => u.caseKey === caseKey)) return;
  // Reserve a row before awaiting the response, so a slow file cannot be omitted from a batch.
  const row = {caseKey, name: btn.firstChild.textContent, pending: true};
  form.files.push(row);
  renderSup();
  try {
    const url = '/api/cases/' + encodeURIComponent(S.flow.case) + '/files/' + encodeURIComponent(caseKey);
    const up = await api(url + '?study=' + encodeURIComponent(form.study), {method: 'POST'});
    Object.assign(row, up, {pending: false});
  } catch (err) {
    row.pending = false;
    row.error = '载入失败：' + err.message + '。移除此项后可以重试。';
  }
  if (form === S.sup) renderSup();
}

async function submitSupplements() {
  const form = S.sup;
  if (form.saving || !form.files.length || form.files.some(u => u.pending || u.error)) return;
  const note = document.getElementById('snote').value;
  const error = document.getElementById('superror');
  error.hidden = true;
  const total = form.files.length;
  form.saving = true;
  renderSup();
  try {
    while (form.files.length) {
      const u = form.files[0];
      await api('/api/studies/' + encodeURIComponent(form.study) + '/materials', {method: 'POST',
        body: {upload_id: u.id, kind: u.kind, version: u.version || '', meta: u.meta || {}, note}});
      if (u.caseKey) form.saved.add(u.caseKey);
      form.files.shift();  // A retry only sends files the server has not yet accepted.
    }
  } catch (err) {
    form.saving = false;
    if (form === S.sup && $dlg.open) {
      renderSup();
      error.textContent = '本次已提交 ' + (total - form.files.length) + ' 份。「' + form.files[0].name +
        '」提交失败：' + err.message + '。请检查列表中的剩余材料后重试。';
      error.hidden = false;
    }
    return;
  }
  form.saving = false;
  if (form !== S.sup || S.study?.code !== form.study) return;
  if (document.getElementById('suplist')) closeDialog();
  toast('已提交 ' + total + ' 份补正材料');
  S.me = await api('/api/me');
  renderHeader();
  render(true);
}

export {
  highlightInDoc, loadSupplement, openDoc, prereviewCard, quoteBlock, renderSup, startupCards,
  startupDialog, startupPost, submitSupplements,
};
