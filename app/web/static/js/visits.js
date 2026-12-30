import {
  QSTATUS_PILL, S, api, closeDialog, emptyCard, entryNote, esc, hm, md, openDialog,
  pstatus, render, toast, ymd,
} from './core.js';
import { watchJob } from './jobs.js';
import { scheduleCard } from './schedule.js';
import { quoteBlock } from './startup.js';

/* ---------- 研究详情：访视与 eCRF ---------- */
const VISIT_FILTER = {f: 'done'};
const VSTATE_CLS = {'已完成': 'st-ok', '超窗': 'st-danger', '窗口期内': 'st-warn', '缺失': 'st-danger', '未到期': 'st-muted'};
const LEVEL_CLS = {'高': 'pill-danger', '中': 'pill-warn', '低': 'pill-muted'};
async function visitsTab(d) {
  const r = await api('/api/studies/' + encodeURIComponent(d.study.code) + '/visits');
  S.visits = r; S.schedView = r.schedule; S.entry = r.entry;
  const sched = scheduleCard(r.schedule, d.study.code);
  const e = r.entry || {};
  const entryBar = e.allowed && e.can && e.has_schedule ? '<div class="entrybar card">' + entryNote(e) + '<button type="button" class="btn btn-sm" data-ent="subject">登记受试者</button></div>' : '';
  if (!r.visits.length) return sched + entryBar + emptyCard('还没有访视', r.schedule && r.schedule.self_built
    ? (r.schedule.schedule.length ? '访视计划已确认。登记受试者后，按首次给药日（D1）生成访视。' : '先核对并确认上面的访视计划，再登记受试者。')
    : '受试者入组并首次给药后，访视按方案日程生成。');
  const f = VISIT_FILTER.f;
  const rows = r.visits.filter(v => f === 'all' || (f === 'done' ? ['已完成', '超窗'].includes(v.state) : f === 'window' ? ['窗口期内', '缺失'].includes(v.state) : !v.qc && v.can_qc))
    .sort((a, b) => (b.actual_on || b.planned_on || '').localeCompare(a.actual_on || a.planned_on || ''));
  const n = k => r.visits.filter(v => k === 'done' ? ['已完成', '超窗'].includes(v.state) : k === 'window' ? ['窗口期内', '缺失'].includes(v.state) : k === 'todo' ? !v.qc && v.can_qc : true).length;
  const qcCell = v => {
    if (!v.qc) return v.can_qc ? '<span class="muted">未质控</span>' : '<span class="muted">—</span>';
    if (!v.qc.findings) return '<span class="st st-ok">无发现</span><span class="sub">' + hm(v.qc.at) + '</span>';
    return '<span class="st st-warn">' + v.qc.findings + ' 条发现</span><span class="sub">' +
      v.qc.proposals.map(p => '<a href="#proposal/' + p.id + '">' + esc(p.code) + '</a> ' + esc(p.status || '')).join('<br>') +
      (v.qc.hints ? (v.qc.proposals.length ? '<br>' : '') + '提示 ' + v.qc.hints + ' 条' : '') + '</span>';
  };
  return sched + entryBar + '<div class="filterbar card"><div class="filter-row"><div class="seg" role="group" aria-label="访视筛选">' +
      [['done', '已完成'], ['todo', '待质控'], ['window', '窗口期内 / 缺失'], ['all', '全部']].map(([k, l]) =>
        '<button type="button" data-vf="' + k + '" aria-pressed="' + (f === k) + '">' + l + ' <span class="n">' + n(k) + '</span></button>').join('') + '</div>' +
      (r.can_qc && r.pending ? '<button type="button" class="btn btn-primary btn-sm" data-qcbatch="' + esc(d.study.code) + '" style="margin-left:auto">批量质控（近 ' + r.recent_days + ' 天 ' + r.pending + ' 个）</button>' : '') +
    '</div><p class="muted" style="margin:0;font-size:12px">系统检查时间窗、检验和必填项。接入模型后还会提取可疑症状并核对原文。质疑经研究团队复核、DM 或 CRA 签发后写入模拟 EDC。</p></div>' +
    (rows.length ? '<section class="card flush"><div class="tbl-box"><table class="tbl"><thead><tr><th>受试者</th><th>访视</th><th>计划 / 窗口</th><th>实际</th><th>状态</th><th>数据</th><th>质控</th><th></th></tr></thead><tbody>' +
      rows.map(v => '<tr><td class="nw code">' + esc(v.subject) + '</td><td class="nw">' + esc(v.name) + ' <span class="mono muted">D' + v.day + '</span></td>' +
        '<td class="nw mono">' + md(v.planned_on) + '<span class="sub">' + md(v.window[0]) + ' ~ ' + md(v.window[1]) + '</span></td>' +
        '<td class="nw mono">' + md(v.actual_on) + '</td><td class="nw"><span class="st ' + (VSTATE_CLS[v.state] || 'st-muted') + '">' + esc(v.state) + '</span></td>' +
        '<td class="nw">' + (v.has_ecrf ? 'eCRF ✓' : '<span class="muted">eCRF —</span>') + (v.labs ? '<span class="sub">检验 ' + v.labs + (v.abnormal ? ' · <span class="err">异常 ' + v.abnormal + '</span>' : '') + '</span>' : '') + '</td>' +
        '<td>' + qcCell(v) + '</td>' +
        '<td class="nw"><div class="seg"><button type="button" class="btn btn-sm" data-visit="' + v.id + '">查看</button>' +
          (v.can_qc ? '<button type="button" class="btn btn-sm' + (v.qc ? '' : ' btn-primary') + '" data-qcvisit="' + v.id + '">' + (v.qc ? '重新质控' : (S.me.model_configured ? 'AI 质控' : '规则质控')) + '</button>' : '') + '</div></td></tr>').join('') +
      '</tbody></table></div></section>' : emptyCard('没有符合条件的访视', '换一个筛选看看。'));
}
function ecrfHtml(obj) {
  const val = v => v === null || v === undefined ? '<span class="err">（空）</span>' : esc(typeof v === 'object' ? JSON.stringify(v) : v);
  return '<dl class="dl ecrf">' + Object.entries(obj || {}).map(([k, v]) => {
    if (Array.isArray(v)) return '<dt>' + esc(k) + '</dt><dd>' + v.map(x => typeof x === 'object' ? '<div class="sub-dl">' + ecrfHtml(x) + '</div>' : val(x)).join('') + '</dd>';
    if (v && typeof v === 'object') return '<dt>' + esc(k) + '</dt><dd><div class="sub-dl">' + ecrfHtml(v) + '</div></dd>';
    return '<dt>' + esc(k === 'clinical_significance' ? '临床意义' : k === 'done_on' ? '检查日期' : k === 'value' ? '数值' : k === 'unit' ? '单位' : k === 'result' ? '结果' : k) + '</dt><dd>' + val(v) + '</dd>';
  }).join('') + '</dl>';
}
async function openVisit(id) {
  let v;
  try { v = await api('/api/visits/' + encodeURIComponent(id)); }
  catch (err) { toast('无法打开：' + err.message); return; }
  const q = v.qc;
  const finding = f => '<li class="finding"><div class="f-h"><span class="pill ' + (LEVEL_CLS[f.level] || 'pill-muted') + '">' + esc(f.level) + '</span>' +
      '<span class="mono muted" style="font-size:11px">' + esc(f.rule_id) + '</span><b>' + esc(f.title) + '</b><span class="src' + (f.source.includes('模型') ? ' ai' : '') + '">' + esc(f.source) + '</span></div>' +
    '<p>' + esc(f.conclusion) + '</p>' +
    (f.quote && f.quote.text ? quoteBlock(f.quote, null, false) : '') +
    '<p class="f-out">' + (f.outcome === 'proposal' ? '→ 提案 <a href="#proposal/' + f.proposal_id + '" data-dlg="cancel">' + esc(f.proposal_code) + '</a> ' + pstatus(f.proposal_status || '待审阅')
      : '仅提示：' + esc(f.reason || '')) + '</p></li>';
  openDialog('<h2 id="dlg-title">' + esc(v.subject) + ' · ' + esc(v.name) + ' <span class="mono muted" style="font-size:13px">D' + v.day + '</span></h2>' +
    '<p class="muted">计划 ' + ymd(v.planned_on) + ' · 窗口 ' + md(v.window[0]) + ' ~ ' + md(v.window[1]) + ' · 实际 ' + ymd(v.actual_on) + ' · <span class="st ' + (VSTATE_CLS[v.state] || 'st-muted') + '">' + esc(v.state) + '</span></p>' +
    '<div class="vgrid"><div>' +
      '<h3 class="label-h">质控结果</h3>' +
      (q ? '<p class="muted" style="font-size:12px;margin:2px 0 8px">' + hm(q.at) + ' · ' + esc(q.by) + ' 发起 · ' + esc(q.model || '—') + (q.error ? ' · <span class="err">病程抽取未完成：' + esc(q.error) + '</span>' : '') + '</p>' +
        (q.findings.length ? '<ul class="findings">' + q.findings.map(finding).join('') + '</ul>' : '<p class="st st-ok" style="margin:0 0 8px">未发现问题</p>') +
        (q.candidates.length || q.rejected.length ? '<h3 class="label-h" style="margin-top:14px">病程中的症状候选（模型抽取，原句已核对）</h3><ul class="eth">' +
          q.candidates.map(c => '<li><span class="pill ' + (c.covered_by ? 'pill-ok' : 'pill-warn') + '">' + (c.covered_by ? '已有记录' : '未见记录') + '</span><div style="flex:1;min-width:0"><b>' + esc(c.term) + '</b> <span class="mono muted" style="font-size:11px">' + esc(c.source) + (c.covered_by ? ' → ' + esc(c.covered_by) : '') + '</span>' + quoteBlock(c.quote, null, true) + '</div></li>').join('') +
          q.rejected.map(c => '<li><span class="pill pill-muted">未采信</span><div style="flex:1;min-width:0"><b>' + esc(c.term) + '</b> <span class="muted" style="font-size:12px">' + esc(c.reason) + '</span></div></li>').join('') + '</ul>' : '')
        : '<p class="muted">还没有运行质控。</p>') +
    '</div><div>' +
      '<h3 class="label-h">eCRF</h3>' + (Object.keys(v.ecrf).length ? ecrfHtml(v.ecrf) : '<p class="muted">没有 eCRF 数据</p>') +
      (v.labs.length ? '<h3 class="label-h" style="margin-top:12px">检验</h3><table class="tbl"><tbody>' + v.labs.map(l => {
        const hi = l.ref_high != null && l.value > l.ref_high, lo = l.ref_low != null && l.value < l.ref_low;
        return '<tr><td class="mono" style="font-size:11px">' + esc(l.ref) + '</td><td>' + esc(l.item) + '</td><td class="num' + (hi || lo ? ' err' : '') + '">' + esc(l.value) + ' ' + esc(l.unit) + (hi ? ' ↑' : lo ? ' ↓' : '') + '</td><td class="muted num">' + esc(l.ref_low) + '–' + esc(l.ref_high) + '</td></tr>'; }).join('') + '</tbody></table>' : '') +
      '<h3 class="label-h" style="margin-top:12px">病程记录（访视前后窗口）</h3>' + (v.notes.length ? v.notes.map(n => '<div class="note"><span class="mono muted" style="font-size:11px">' + esc(n.ref) + ' · ' + md(n.written_on) + ' · ' + esc(n.kind) + '</span><p>' + esc(n.text) + '</p></div>').join('') : '<p class="muted">窗口内没有病程记录</p>') +
      (v.aes.length ? '<h3 class="label-h" style="margin-top:12px">已记录的 AE</h3><p style="margin:0;font-size:13px">' + v.aes.map(a => '<span class="mono muted" style="font-size:11px">' + esc(a.ref) + '</span> ' + esc(a.term)).join('；') + '</p>' : '') +
    '</div></div>' +
    (v.entry && v.entry.can ? '<div class="entrybox">' + entryNote(v.entry) + '<div class="seg">' +
      [['visit', v.actual_on ? '修改访视记录' : '记录访视完成'], ['lab', '录入检验'], ['note', '录入病程'], ['ae', '记录 AE / SAE'], ['exposure', '录入用药']]
        .map(([k, l]) => '<button type="button" class="btn btn-sm" data-ent="' + k + '">' + l + '</button>').join('') + '</div></div>' : '') +
    '<div class="dlg-f">' + (v.can_qc ? '<button type="button" class="btn btn-primary" data-qcvisit="' + v.id + '">' + (q ? '重新质控' : (S.me.model_configured ? 'AI 质控' : '规则质控')) + '</button>' : '') + '<button type="button" class="btn" data-dlg="cancel">关闭</button></div>');
  S.curVisit = v;
}
async function startQc(path, label, visitId) {
  let r;
  try { r = await api(path, {method: 'POST'}); }
  catch (err) { toast('无法开始：' + err.message); return; }
  closeDialog();
  watchJob(r.job, {running: '正在质控 ' + label, done: '质控完成', failed: '质控没有完成',
    note: '规则核查不经过模型；病程里的症状由模型抽取并逐字核对原句；每条发现的 Query 草稿都要经过 CRC 审阅、DM / CRA 签发。',
    link: job => job.result.proposal_id ? ['#proposal/' + job.result.proposal_id, '去审阅'] : job.result.proposals.length ? ['#proposals', '查看提案（' + job.result.proposals.length + '）'] : null,
    onDone: job => {
      toast('质控完成：' + job.result.findings + ' 条发现，生成 ' + job.result.proposals.length + ' 条提案');
      if (S.view === 'study' && S.tab === 'visits') { render(true).then(() => { if (visitId) openVisit(visitId); }); }
      else if (S.view === 'todo') render(true);
    }});
}

/* ---------- 研究详情：Query 与质量 ---------- */
async function queriesTab(d) {
  const r = await api('/api/studies/' + encodeURIComponent(d.study.code) + '/queries');
  if (!r.queries.length) return emptyCard('没有 Query', '该研究目前没有数据质疑。');
  return '<section class="card flush"><div class="tbl-box"><table class="tbl"><thead><tr><th>编号</th><th>受试者 / 访视</th><th>内容</th><th>状态</th><th>期限</th><th>回复</th><th>操作</th></tr></thead><tbody>' +
    r.queries.map(q => {
      const ops = [];
      if (q.proposal) ops.push('<a class="btn btn-sm" href="#proposal/' + q.proposal.id + '">查看提案 ' + esc(q.proposal.code) + '</a>');
      else if (q.can_draft && S.me.model_configured) ops.push('<button type="button" class="btn btn-primary btn-sm" data-op="draft_reply" data-target="' + esc(q.code) + '">AI 草拟回复</button>');
      if (q.can_close) ops.push('<button type="button" class="btn btn-sm" data-op="close_query" data-target="' + esc(q.code) + '">关闭 Query</button>');
      return '<tr><td class="nw code">' + esc(q.code) + '</td><td class="nw">' + esc(q.subject || '—') + '<span class="sub">' + esc(q.visit || '') + '</span></td>' +
        '<td>' + esc(q.text) + '<span class="sub">' + md(q.opened_on) + ' · ' + esc(q.opened_by) + ' 提出</span></td>' +
        '<td class="nw"><span class="pill ' + (QSTATUS_PILL[q.status] || 'pill-muted') + '">' + esc(q.status) + '</span>' +
          (q.proposal ? '<span class="sub">提案' + esc(q.proposal.status) + '</span>' : '') + '</td>' +
        '<td class="nw">' + (q.overdue_days ? '<span class="st st-danger">逾期 ' + q.overdue_days + ' 天</span>' : '<span class="mono">' + md(q.due_on) + '</span>') + '</td>' +
        '<td>' + (q.answer ? esc(q.answer) + (q.answered_by ? '<span class="sub">' + esc(q.answered_by) + ' · ' + md(q.answered_on) + ' 回复' +
          (q.closed_by ? '；' + esc(q.closed_by) + ' · ' + md(q.closed_on) + ' 关闭' : '') + '</span>' : '') : '<span class="muted">—</span>') + '</td>' +
        '<td><div class="seg">' + (ops.join('') || '<span class="muted">—</span>') + '</div></td></tr>';
    }).join('') + '</tbody></table></div></section>' +
    '<p class="muted" style="margin:0">接入模型后可草拟回复，CRC 或研究者确认后写入模拟 EDC。仅 DM 或 CRA 可关闭 Query。</p>';
}

export { VISIT_FILTER, openVisit, queriesTab, startQc, visitsTab };
