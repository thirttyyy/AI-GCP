import {
  $view, DOC_PILL, GATE_TEXT, IC, S, STAGES, SUBJ_CLS, actor, api, bar, emptyCard,
  entryNote, esc, hm, md, src, stage, tier, ymd,
} from './core.js';
import { safetyTab } from './safety.js';
import { prereviewCard, startupCards } from './startup.js';
import { openVisit, queriesTab, visitsTab } from './visits.js';

/* ---------- 研究列表 ---------- */
async function vStudies() {
  const d = await api('/api/studies');
  const all = d.studies;
  const stages = ['全部'].concat(STAGES.filter(s => all.some(x => x.stage === s)));
  if (!stages.includes(S.stage)) S.stage = '全部';
  const list = S.stage === '全部' ? all : all.filter(x => x.stage === S.stage);
  const sum = k => all.reduce((n, x) => n + (x.counts[k] || 0), 0);
  const overdue = sum('overdue_queries');
  const u = S.me.user;
  $view.innerHTML =
    '<div class="pagehead"><div><h1>研究</h1><p>' + esc(u.short) + ' · ' + esc(u.role_name) +
    (S.me.sees_all ? ' · 机构视角：可查看全部研究' : ' · 只显示你所在研究团队的研究') + '</p>' +
    (S.me.can_apply ? '<p style="margin-top:10px"><a class="btn btn-primary btn-sm" href="#new-study">新建立项申请</a></p>' : '') + '</div>' +
    '<div class="kpis">' +
      '<div class="kpi"><span>可见研究</span><b>' + all.length + '</b></div>' +
      '<div class="kpi"><span>已入组受试者</span><b>' + all.filter(x => x.stage === '实施中').reduce((n, x) => n + x.counts.enrolled, 0) + '</b></div>' +
      '<div class="kpi"><span>待回复 Query' + (overdue ? ' · 逾期 ' + overdue : '') + '</span><b class="' + (overdue ? 'warn' : '') + '">' + sum('open_queries') + '</b></div>' +
      '<div class="kpi"><span>待上报 SAE</span><b class="' + (sum('open_sae') ? 'danger' : '') + '">' + sum('open_sae') + '</b></div>' +
    '</div></div>' +
    '<div class="seg" role="group" aria-label="按阶段筛选">' + stages.map(s =>
      '<button type="button" data-stage="' + esc(s) + '" aria-pressed="' + (s === S.stage) + '">' + esc(s) +
      (s === '全部' ? '' : ' ' + all.filter(x => x.stage === s).length) + '</button>').join('') + '</div>' +
    (list.length ? '<section class="card flush"><div class="tbl-box"><table class="tbl"><thead><tr>' +
      '<th>编号</th><th>研究</th><th>阶段</th><th>PI</th><th>入组 / 启动时限</th><th>门禁</th><th>待处理</th><th>我的角色</th>' +
      '</tr></thead><tbody>' + list.map(studyRow).join('') + '</tbody></table></div></section>'
      : emptyCard('当前身份没有可见的研究', '研究按团队成员关系授权；机构办与伦理秘书可查看全部研究。'));
}
function studyRow(x) {
  const c = x.counts;
  let enroll;
  if (x.stage === '待受理' || x.stage === '已退回') {
    enroll = '<span class="t muted">' + (x.stage === '待受理' ? '等待机构办受理' : '申请已退回') + '</span>';
  } else if (x.startup) {
    const left = x.startup.days_left;
    enroll = '<div class="prog"><span class="t">距 ' + x.startup.target_weeks + ' 周时限 <b class="' + (left < 30 ? 'err' : '') + '">' +
      (left >= 0 ? left + ' 天' : '已超 ' + (-left) + ' 天') + '</b></span>' +
      bar(x.startup.elapsed_days, x.startup.target_weeks * 7, left < 30 ? 'warn' : '') + '</div>';
  } else {
    enroll = '<div class="prog"><span class="t">' + c.enrolled + ' / ' + c.target + (c.screening ? ' · 筛选中 ' + c.screening : '') + '</span>' + bar(c.enrolled, c.target) + '</div>';
  }
  const g = x.gates;
  const gate = '<span class="num">' + g.ok + ' / ' + g.total + '</span>' +
    (g.attention.length ? '<span class="sub">' + esc(g.attention.join('、')) + '</span>' : '');
  const todo = [];
  if (c.open_sae) todo.push('<span class="pill pill-danger">SAE ' + c.open_sae + '</span>');
  if (c.open_queries) todo.push('<span class="pill ' + (c.overdue_queries ? 'pill-warn' : 'pill-muted') + '">Query ' + c.open_queries + (c.overdue_queries ? ' · 逾期 ' + c.overdue_queries : '') + '</span>');
  const href = '#study/' + encodeURIComponent(x.code);
  return '<tr>' +
    '<td class="nw"><a class="code" href="' + href + '">' + esc(x.code) + '</a>' +
      (x.application_no && x.application_no !== x.code ? '<span class="sub mono">申请 ' + esc(x.application_no) + '</span>' : '') + '</td>' +
    '<td class="title-cell"><a href="' + href + '">' + esc(x.short_title || x.title) + '</a><span class="sub">' + esc(x.phase) + ' · ' + esc(x.department) + ' · ' + esc(x.sponsor) + '</span></td>' +
    '<td class="nw">' + stage(x.stage) + '</td>' +
    '<td class="nw">' + esc(x.pi_name) + '</td>' +
    '<td>' + enroll + '</td>' +
    '<td>' + gate + '</td>' +
    '<td><div class="seg">' + (todo.join('') || '<span class="muted">—</span>') + '</div></td>' +
    '<td class="nw">' + (x.my_role_label ? esc(x.my_role_label) : '<span class="muted">机构视角</span>') + '</td></tr>';
}

/* ---------- 研究详情 ---------- */
const TABS = [
  {key: 'overview', label: '概览'}, {key: 'subjects', label: '受试者'}, {key: 'documents', label: '文件'},
  {key: 'queries', label: 'Query 与质量'}, {key: 'visits', label: '访视与 eCRF'}, {key: 'safety', label: 'AE / SAE'}
];
async function vStudy() {
  let d;
  try { d = await api('/api/studies/' + encodeURIComponent(S.code)); }
  catch (e) {
    if (e.status === 404) {
      $view.innerHTML = emptyCard('没有这个研究，或当前身份无权查看', '研究按团队成员关系授权。切换到研究团队成员或机构办身份后再试。',
        '<a class="btn" href="#studies">返回研究列表</a>');
      return;
    }
    throw e;
  }
  const st = d.study, c = d.counts;
  if (st.code !== S.code) { location.replace('#study/' + encodeURIComponent(st.code) + (S.tab !== 'overview' ? '/' + S.tab : '')); return; }
  S.flow = d.startup_flow; S.study = st;
  const f = d.startup_flow;
  const tabs = TABS.map(t => {
    const n = t.key === 'subjects' ? d.subjects.length : t.key === 'documents' ? d.documents.length : null;
    return '<a href="#study/' + encodeURIComponent(st.code) + '/' + t.key + '"' + (S.tab === t.key ? ' aria-current="page"' : '') +
      (t.later ? ' class="later"' : '') + '>' + esc(t.label) + (n != null ? ' <span class="n">' + n + '</span>' : '') +
      (t.later ? ' <span class="n">第 ' + t.later + ' 步</span>' : '') + '</a>';
  }).join('');
  const sev = k => f ? f.findings.filter(x => x.severity === k).length : 0;
  const kpis = f && st.stage !== '立项中' && st.stage !== '实施中'
    ? '<div class="kpi"><span>申请编号</span><b class="num mono" style="font-size:18px">' + esc(f.application.application_no || st.code) + '</b></div>' +
      '<div class="kpi"><span>提交</span><b class="num" style="font-size:20px">' + md(f.application.applied_on) + '</b></div>' +
      '<div class="kpi"><span>阻断项</span><b class="' + (sev('阻断') ? 'danger' : '') + '">' + sev('阻断') + '</b></div>' +
      '<div class="kpi"><span>需补正</span><b class="' + (sev('需补正') ? 'warn' : '') + '">' + sev('需补正') + '</b></div>'
    : st.stage === '立项中' && d.startup
    ? '<div class="kpi"><span>立项受理</span><b class="num" style="font-size:20px">' + md(d.startup.accepted_on) + '</b></div>' +
      '<div class="kpi"><span>启动时限</span><b class="num" style="font-size:20px">' + md(d.startup.deadline) + '</b></div>' +
      '<div class="kpi"><span>剩余天数</span><b class="' + (d.startup.days_left < 30 ? 'danger' : '') + '">' + d.startup.days_left + '</b></div>' +
      '<div class="kpi"><span>门禁通过</span><b>' + d.gate_summary.ok + '<span class="muted" style="font-size:14px"> / ' + d.gate_summary.total + '</span></b></div>'
    : '<div class="kpi"><span>入组</span><b>' + c.enrolled + '<span class="muted" style="font-size:14px"> / ' + c.target + '</span></b></div>' +
      '<div class="kpi"><span>窗口期内访视</span><b class="' + (c.visits['窗口期内'] ? 'warn' : '') + '">' + c.visits['窗口期内'] + '</b></div>' +
      '<div class="kpi"><span>待回复 Query' + (c.overdue_queries ? ' · 逾期 ' + c.overdue_queries : '') + '</span><b class="' + (c.overdue_queries ? 'warn' : '') + '">' + c.open_queries + '</b></div>' +
      '<div class="kpi"><span>待上报 SAE</span><b class="' + (c.open_sae ? 'danger' : '') + '">' + c.open_sae + '</b></div>';
  let body;
  if (S.tab === 'subjects') body = subjectsTab(d);
  else if (S.tab === 'documents') body = documentsTab(d);
  else if (S.tab === 'queries') body = await queriesTab(d);
  else if (S.tab === 'visits') body = await visitsTab(d);
  else if (S.tab === 'safety') body = await safetyTab(d);
  else body = overviewTab(d);
  S.entry = d.entry;
  $view.innerHTML =
    '<nav class="crumbs" aria-label="位置"><a href="#studies">研究</a>' + IC.arrow + '<span class="code">' + esc(st.code) + '</span></nav>' +
    '<div class="pagehead"><div style="max-width:760px">' +
      '<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:6px">' + stage(st.stage) +
        '<span class="pill pill-muted">' + esc(st.phase) + '</span><span class="pill pill-muted">方案 ' + esc(st.protocol_version) + '</span>' +
        (st.sponsor_protocol_no ? '<span class="pill pill-muted mono">' + esc(st.sponsor_protocol_no) + '</span>' : '') +
        (st.current_icf ? '<span class="pill pill-muted">知情同意书 ' + esc(st.current_icf) + '</span>' : '') + '</div>' +
      '<h1 style="font-size:20px">' + esc(st.title) + '</h1>' +
      '<p>' + esc(st.sponsor) + ' · ' + esc(st.department) + ' · PI ' + esc(st.pi_name) + ' · 你的角色：' +
        (d.my_role ? esc(d.acting_role_label) : esc(d.acting_role_label) + '（机构视角）') + '</p></div>' +
    '<div class="kpis">' + kpis + '</div></div>' +
    '<nav class="tabs" aria-label="研究分区">' + tabs + '</nav>' + body;
  if (S.tab === 'visits' && S.sub) { const id = S.sub; S.sub = null; openVisit(id); }
}

function overviewTab(d) {
  const main = [];
  const f = d.startup_flow;
  if (f) main.push(...startupCards(d, f));
  else if (d.milestones.length) {
    main.push('<section class="card"><div class="card-h"><h2>启动三线进度</h2><span class="side">' +
      (d.startup ? '受理 ' + md(d.startup.accepted_on) + ' · ' + d.startup.target_weeks + ' 周时限 ' + md(d.startup.deadline) : '') + '</span></div>' +
      d.milestones.map(m => '<div class="milestone"><b>' + esc(m.label) + '</b><div>' + bar(m.progress, 100) +
        '<span class="muted" style="font-size:12px">' + esc(m.detail) + '</span></div><span class="num muted">' + (m.date ? md(m.date) : '') + '</span></div>').join('') +
      '</section>');
  }
  if (f && f.prereview) main.push(prereviewCard(f.prereview, {flow: f, code: d.study.code, collapsed: f.stage === '实施中'}));
  else if (f && f.can_prereview && f.stage === '立项中') main.push(prereviewCard(null, {flow: f, code: d.study.code}));
  if (d.gates.length) main.push('<section class="card"><div class="card-h"><h2>门禁</h2><span class="side">' + (f ? '由规则按文件与推进记录实时计算 · ' : '') + '通过 ' + d.gate_summary.ok + ' / ' + d.gate_summary.total + '</span></div><ul class="gates">' +
    d.gates.map(g => '<li>' + (IC[g.status] || IC.pending) + '<div class="g-main"><span class="g-label">' + esc(g.label) + '</span> · <span class="g-note">' +
      esc(g.note) + (g.date && /至$/.test(g.note) ? ' ' + ymd(g.date) : '') + '</span>' +
      (g.date && !/至$/.test(g.note) ? '<span class="g-date">' + ymd(g.date) + '</span>' : '') + '</div><span class="muted" style="font-size:12px">' + esc(GATE_TEXT[g.status] || g.status) + '</span>' + src(g.source) + '</li>').join('') +
    '</ul></section>');
  if (d.schedule.length) {
    main.push('<section class="card flush"><div class="card-h" style="padding:16px 20px 0"><h2>访视日程（方案 ' + esc(d.study.protocol_version) + '）</h2><span class="side">窗口期按方案日计算</span></div>' +
      '<div class="tbl-box"><table class="tbl"><thead><tr><th>访视</th><th>说明</th><th>方案日</th><th>时间窗</th></tr></thead><tbody>' +
      d.schedule.map(v => '<tr><td class="nw">' + esc(v.name) + '</td><td>' + esc(v.label) + '</td><td class="nw mono">D' + v.day + '</td><td class="nw mono">' +
        (v.before || v.after ? '−' + v.before + ' / +' + v.after + ' 天' : '当日') + '</td></tr>').join('') + '</tbody></table></div></section>');
  }
  if (d.clauses.length) {
    main.push('<section class="card"><div class="card-h"><h2>方案要点</h2><span class="side">AI 引用方案时使用这些条款编号</span></div><ul class="rows">' +
      d.clauses.map(cl => '<li><span class="ref" style="flex-shrink:0">[P#' + esc(cl.id) + ']</span><div><b>' + esc(cl.title) + '</b> <span class="muted">p.' + esc(cl.page) + '</span><br>' + esc(cl.text) + '</div></li>').join('') +
      '</ul></section>');
  }
  const side = [];
  const groups = [['auto', 'AI 可自动执行（只读、留痕）'], ['propose', 'AI 提议，你审批后执行'], ['never', '仅限人工，AI 只准备材料']];
  side.push('<section class="card"><div class="card-h"><h2>你在本研究中的权限</h2><span class="side">' + esc(d.acting_role_label) + '</span></div>' +
    groups.filter(([k]) => d.my_actions[k].length).map(([k, label]) => '<div class="actions-group"><h3>' + esc(label) + '</h3><ul>' +
      d.my_actions[k].map(a => '<li><span>' + esc(a.label) + (a.note ? '<span class="muted" style="font-size:12px"> · ' + esc(a.note) + '</span>' : '') + '</span>' + tier(a.tier, a.tier_label) + '</li>').join('') +
      '</ul></div>').join('') + '</section>');
  side.push('<section class="card"><div class="card-h"><h2>研究团队</h2><span class="side">' + d.team.length + ' 人</span></div>' +
    (d.team.length ? '<ul class="rows">' + d.team.map(m => '<li><span class="pill pill-muted" style="min-width:56px;justify-content:center">' + esc(m.study_role_label) + '</span><div><b>' +
      esc(m.name) + '</b> <span class="muted">' + esc(m.title) + '</span></div></li>').join('') + '</ul>' : '<p class="muted" style="margin:0">尚未配置研究团队成员。</p>') + '</section>');
  side.push('<section class="card"><div class="card-h"><h2>最近稽查轨迹</h2><a class="side" href="#audit">查看全部</a></div>' +
    (d.recent_audit.length ? '<ul class="rows">' + d.recent_audit.map(e => '<li><span class="ts">' + hm(e.ts) + '</span>' + actor(e) + '<span>' + esc(e.action) + '</span></li>').join('') + '</ul>'
      : '<p class="muted" style="margin:0">本研究还没有稽查事件。发起质控或审批提案后，可以在这里追溯操作。</p>') + '</section>');
  return '<div class="cols"><div class="col-main">' + main.join('') + '</div><aside class="col-side" aria-label="权限与团队">' + side.join('') + '</aside></div>';
}

function nextVisit(v) {
  if (!v) return '<span class="muted">—</span>';
  const name = esc(v.name) + ' <span class="mono muted">' + md(v.planned_on) + '</span>';
  if (v.state === '窗口期内') {
    const t = v.closes_in === 0 ? '窗口今天关闭' : '窗口 ' + v.closes_in + ' 天后关闭';
    return name + '<span class="sub"><span class="st st-warn">' + t + '</span>' + (v.booked ? ' <span class="pill pill-ok">已预约</span>' : ' <span class="pill pill-warn">未预约</span>') + '</span>';
  }
  if (v.state === '缺失') return name + '<span class="sub"><span class="st st-danger">窗口已过，未见访视记录</span></span>';
  return name + '<span class="sub muted">窗口 ' + md(v.window[0]) + ' ~ ' + md(v.window[1]) + '</span>';
}
function subjectsTab(d) {
  const e = d.entry || {};
  const entryBar = e.allowed ? '<div class="entrybar card">' + entryNote(e) + (e.can ? (e.has_schedule ? '<button type="button" class="btn btn-primary btn-sm" data-ent="subject">登记受试者</button>'
      : '<a class="btn btn-sm" href="#study/' + encodeURIComponent(d.study.code) + '/visits">先确认访视计划</a>') : '') + '</div>' : '';
  if (!d.subjects.length) return entryBar + emptyCard('还没有受试者', ['待受理', '立项中'].includes(d.study.stage) ? '研究尚在立项阶段，启动会后才会开始筛选。'
    : e.allowed ? '体验环境：确认访视计划后，在这里登记受试者（正式部署时从 HIS / EDC 读取）。'
    : d.study.stage === '实施中' ? '研究已进入实施，受试者筛选从这里开始（候选预筛将在后续步骤上线）。' : '还没有受试者记录。');
  const reconsent = d.subjects.filter(x => x.needs_reconsent).map(x => x.code);
  return entryBar + (reconsent.length ? '<div class="notice warn">' + IC.warn + '<span>知情同意书 ' + esc(d.study.current_icf) + ' 已生效，' + reconsent.length +
      ' 名在研受试者仍签署旧版本：' + esc(reconsent.join('、')) + '。再次知情的告知与签署由研究者完成。</span></div>' : '') +
    '<section class="card flush"><div class="tbl-box"><table class="tbl"><thead><tr><th>受试者</th><th>状态</th><th>性别 / 年龄</th><th>知情版本</th><th>入组</th><th>访视进度</th><th>下次访视</th><th>待处理</th></tr></thead><tbody>' +
    d.subjects.map(x => {
      const todo = [];
      if (x.open_sae) todo.push('<span class="pill pill-danger">SAE ' + x.open_sae + '</span>');
      if (x.open_queries) todo.push('<span class="pill pill-warn">Query ' + x.open_queries + '</span>');
      if (x.open_ae - x.open_sae > 0) todo.push('<span class="pill pill-muted">AE ' + (x.open_ae - x.open_sae) + '</span>');
      return '<tr><td class="nw code">' + esc(x.code) + '</td>' +
        '<td class="nw"><span class="st ' + (SUBJ_CLS[x.status] || 'st-muted') + '">' + esc(x.status) + '</span></td>' +
        '<td class="nw">' + esc(x.sex) + ' · ' + esc(x.age) + '</td>' +
        '<td class="nw"><span class="mono">' + esc(x.consent_version) + '</span>' + (x.needs_reconsent ? ' <span class="pill pill-warn">需再次知情</span>' : '') + '</td>' +
        '<td class="nw mono">' + md(x.enrolled_on) + '</td>' +
        '<td>' + (x.visits_total ? '<div class="prog"><span class="t">' + x.visits_done + ' / ' + x.visits_total + '</span>' + bar(x.visits_done, x.visits_total) + '</div>' : '<span class="muted">—</span>') + '</td>' +
        '<td>' + nextVisit(x.next_visit) + '</td>' +
        '<td><div class="seg">' + (todo.join('') || '<span class="muted">—</span>') + '</div></td></tr>';
    }).join('') + '</tbody></table></div></section>';
}
function documentsTab(d) {
  if (!d.documents.length) return emptyCard('还没有文件', '该研究还没有归档文件。');
  return '<section class="card flush"><div class="tbl-box"><table class="tbl"><thead><tr><th>编号</th><th>类别</th><th>文件</th><th>版本</th><th>状态</th><th>生效日期</th><th>来源</th><th></th></tr></thead><tbody>' +
    d.documents.map(x => '<tr><td class="nw mono" style="font-size:12px">' + esc(x.ref) + '</td><td class="nw">' + esc(x.kind) + '</td><td>' + (x.status === '已替代' ? '<span class="muted">' + esc(x.title) + '</span>' : esc(x.title)) +
      (x.note ? '<span class="sub">' + esc(x.note) + '</span>' : '') + (x.uploaded_by ? '<span class="sub">' + esc(x.uploaded_by) + ' 提交</span>' : '') + '</td><td class="nw mono">' + (esc(x.version) || '—') + '</td>' +
      '<td class="nw"><span class="pill ' + (DOC_PILL[x.status] || 'pill-muted') + '">' + esc(x.status) + '</span></td>' +
      '<td class="nw mono">' + ymd(x.effective_on) + '</td><td class="nw">' + src(x.source) + '</td>' +
      '<td class="nw">' + (x.has_content ? '<button type="button" class="btn btn-sm" data-doc="' + x.id + '">查看正文</button>' : '') + '</td></tr>').join('') +
    '</tbody></table></div></section>' +
    '<p class="muted" style="margin:0">有电子正文的文件可以查看全文；AI 预检引用的原文就是从这里逐字核对的。</p>';
}

export { vStudies, vStudy };
