import {
  $view, IC, KIND_LABEL, S, TIER_LABEL, URG, URG_CLS, api, emptyCard, esc, hm, pstatus,
  tier,
} from './core.js';

/* ---------- 我的待办 ---------- */
function opButton(op) {
  if (op.op === 'open_proposal') return '<a class="btn btn-primary btn-sm" href="#proposal/' + esc(op.target) + '">' + esc(op.label) + '</a>';
  if (op.op === 'run_qc_batch') return '<button type="button" class="btn btn-primary btn-sm" data-qcbatch="' + esc(op.target) + '">' + esc(op.label) + '</button>';
  if (op.op === 'open_study') return '<a class="btn btn-primary btn-sm" href="#study/' + encodeURIComponent(op.target) + '">' + esc(op.label) + '</a>';
  return '<button type="button" class="btn btn-primary btn-sm" data-op="' + esc(op.op) + '" data-target="' + esc(op.target) + '">' + esc(op.label) + '</button>';
}
function taskCard(t) {
  return '<article class="card task">' +
    '<div class="task-h">' + tier(t.tier, TIER_LABEL[t.tier] || t.tier) +
      '<span class="st ' + (URG_CLS[t.urgency] || 'st-muted') + '">' + esc(URG[t.urgency] || '') + ' · ' + esc(KIND_LABEL[t.kind] || t.kind) + '</span>' +
      (t.due_label ? '<span class="due' + (t.urgency === 'danger' ? ' danger' : '') + '">' + esc(t.due_label) + '</span>' : '') +
      '<span class="srcs">' + (t.sources || []).map(x => '<span class="src' + (x === 'AI 提案' ? ' ai' : '') + '">' + esc(x) + '</span>').join('') + '</span></div>' +
    '<h2 class="task-t">' + esc(t.title) + '</h2>' +
    (t.detail ? '<p class="task-d">' + esc(t.detail) + '</p>' : '') +
    (t.escalation ? '<p class="task-esc">' + IC.warn + '<span>' + esc(t.escalation) + '</span></p>' : '') +
    '<div class="task-f"><span class="muted">下一步：' + esc(t.next_step) + '</span><span class="task-btns">' +
      (t.op ? opButton(t.op) : '') +
      (t.link && !(t.op && ['open_proposal', 'open_study'].includes(t.op.op)) ? '<a class="btn btn-sm" href="' + esc(t.link) + '">查看</a>' : '') +
    '</span></div></article>';
}
function recentProposals(list) {
  return '<section class="card"><div class="card-h"><h2>最近的提案</h2><a class="side" href="#proposals">提案中心</a></div>' +
    (list.length ? '<ul class="rows">' + list.map(p => '<li><a class="code" href="#proposal/' + p.id + '">' + esc(p.code) + '</a>' +
      '<div style="flex:1;min-width:0">' + esc(p.title) + '<div class="muted" style="font-size:12px">' + hm(p.created_at) + ' · ' + esc(p.created_by) + ' 发起</div></div>' +
      pstatus(p.status) + '</li>').join('') + '</ul>'
      : '<p class="muted" style="margin:0">还没有提案。试试在研究页找到 S007 的访视 3 并运行质控。</p>') + '</section>';
}
const TODO = {cat: 'all', urg: 'all', q: '', layout: 'cards'};
try { TODO.layout = localStorage.getItem('aigcp.todoLayout') || 'cards'; } catch (e) { /* storage unavailable */ }
const CAT_ORDER = ['approve', 'safety', 'visit', 'query', 'quality', 'consent', 'startup'];
async function vTodo() {
  const d = await api('/api/inbox');
  if (!S.me.model_configured) {
    for (const t of d.tasks) {
      if (t.kind === 'proposal') {
        t.detail = t.detail.replace('AI 提案', '提案');
        t.sources = t.sources.map(label => label === 'AI 提案' ? '提案' : label);
      }
      if (t.op?.op === 'draft_reply') {
        t.op = null;
        t.next_step = '核对资料。接入模型后可草拟回复';
      }
      if (t.op?.op === 'draft_sae') {
        t.op.label = '生成 SAE 报告模板';
        t.detail = '系统整理事实和来源，研究团队核对后，由主要研究者填写医学判断并签署。';
      }
      if (t.op?.op === 'run_qc_batch') {
        t.op.label = '批量规则质控';
        t.title = t.title.replace('AI 质控', '质控');
      }
    }
  }
  S.inbox = d;
  const u = S.me.user, sm = d.summary;
  const studySel = document.getElementById('study-sel').value;
  $view.innerHTML = '<div class="pagehead"><div><h1>我的待办</h1><p>' + esc(u.short) + ' · ' + esc(u.role_name) + ' · ' + esc(S.me.today) +
      ' · 根据演示记录和审批进度生成</p></div>' +
    '<div class="kpis"><div class="kpi"><span>待办</span><b>' + sm.total + '</b></div>' +
      '<div class="kpi"><span>紧急</span><b class="' + (sm.danger ? 'danger' : '') + '">' + sm.danger + '</b></div>' +
      '<div class="kpi"><span>待我审批的提案</span><b>' + sm.proposals + '</b></div>' +
      '<div class="kpi"><span>已升级</span><b class="' + (sm.escalated ? 'warn' : '') + '">' + sm.escalated + '</b></div></div></div>' +
    '<div class="cols"><section class="col-main" aria-label="待办列表">' +
      '<div class="filterbar card">' +
        '<div class="seg" role="group" aria-label="按类别筛选" id="tcats"></div>' +
        '<div class="filter-row"><div class="seg" role="group" aria-label="按紧急程度筛选" id="turgs"></div>' +
          '<label class="sr" for="tq">搜索待办</label><input type="search" id="tq" placeholder="搜索受试者、Query 编号、研究…" value="' + esc(TODO.q) + '">' +
          '<div class="seg" role="group" aria-label="显示方式"><button type="button" data-tlayout="cards" aria-pressed="' + (TODO.layout === 'cards') + '">卡片</button>' +
            '<button type="button" data-tlayout="list" aria-pressed="' + (TODO.layout === 'list') + '">列表</button></div></div>' +
        (studySel ? '<p class="muted" style="margin:0;font-size:12px">只显示研究 <span class="code">' + esc(studySel) + '</span> 的待办 · 右上角「研究」切回全部研究</p>' : '') +
      '</div><div id="tasklist"></div>' +
    '</section><aside class="col-side" aria-label="提案动态">' + recentProposals(d.recent_proposals) + '</aside></div>';
  renderTasks();
}
function taskMatches(t, studySel) {
  if (studySel && t.study !== studySel) return false;
  if (TODO.urg !== 'all' && t.urgency !== TODO.urg) return false;
  const q = TODO.q.trim().toLowerCase();
  return !q || [t.title, t.detail, t.study, t.subject, t.next_step].join(' ').toLowerCase().includes(q);
}
function renderTasks() {
  const d = S.inbox, studySel = document.getElementById('study-sel').value;
  const base = d.tasks.filter(t => taskMatches(t, studySel));
  const count = k => base.filter(t => t.category === k).length;
  const cats = CAT_ORDER.filter(k => d.tasks.some(t => t.category === k));
  if (TODO.cat !== 'all' && !cats.includes(TODO.cat)) TODO.cat = 'all';
  const label = k => (d.summary.categories.find(c => c.key === k) || {}).label || k;
  document.getElementById('tcats').innerHTML = '<button type="button" data-tcat="all" aria-pressed="' + (TODO.cat === 'all') + '">全部 <span class="n">' + base.length + '</span></button>' +
    cats.map(k => '<button type="button" data-tcat="' + k + '" aria-pressed="' + (TODO.cat === k) + '"' + (count(k) ? '' : ' class="dim"') + '>' + esc(label(k)) + ' <span class="n">' + count(k) + '</span></button>').join('');
  const byUrg = k => d.tasks.filter(t => (!studySel || t.study === studySel) && t.urgency === k).length;
  document.getElementById('turgs').innerHTML = [['all', '全部'], ['danger', '紧急'], ['warn', '预警'], ['info', '提示']].map(([k, l]) =>
    '<button type="button" data-turg="' + k + '" aria-pressed="' + (TODO.urg === k) + '">' + l + (k === 'all' ? '' : ' <span class="n">' + byUrg(k) + '</span>') + '</button>').join('');
  const list = TODO.cat === 'all' ? base : base.filter(t => t.category === TODO.cat);
  const box = document.getElementById('tasklist');
  if (!d.tasks.length) { box.innerHTML = emptyCard('暂无待办', '当前身份没有需要处理的事项。可以在右上角切换身份看看。'); return; }
  if (!list.length) { box.innerHTML = emptyCard('没有符合条件的待办', '换一个类别、紧急程度或关键词试试。'); return; }
  if (TODO.layout === 'list') { box.innerHTML = taskTable(list); return; }
  if (TODO.cat !== 'all') { box.innerHTML = list.map(taskCard).join(''); return; }
  box.innerHTML = CAT_ORDER.filter(k => list.some(t => t.category === k)).map(k => {
    const rows = list.filter(t => t.category === k);
    return '<div class="tgroup"><h2 class="tgroup-h">' + esc(label(k)) + ' <span class="n">' + rows.length + '</span>' +
      (rows.length > 3 ? '<button type="button" class="btn-link" data-tcat="' + k + '">只看这一类</button>' : '') + '</h2>' + rows.map(taskCard).join('') + '</div>';
  }).join('');
}
function taskTable(list) {
  const label = k => (S.inbox.summary.categories.find(c => c.key === k) || {}).label || k;
  return '<section class="card flush"><div class="tbl-box"><table class="tbl tasks"><thead><tr><th>紧急</th><th>类别</th><th>待办</th><th>研究 / 受试者</th><th>期限</th><th></th></tr></thead><tbody>' +
    list.map(t => '<tr><td class="nw"><span class="st ' + (URG_CLS[t.urgency] || 'st-muted') + '">' + esc(URG[t.urgency] || '') + '</span></td>' +
      '<td class="nw">' + esc(label(t.category)) + '</td>' +
      '<td><b>' + esc(t.title) + '</b>' + (t.next_step ? '<span class="sub">下一步：' + esc(t.next_step) + '</span>' : '') + (t.escalation ? '<span class="sub err">' + esc(t.escalation) + '</span>' : '') + '</td>' +
      '<td class="nw"><span class="code">' + esc(t.study || '—') + '</span>' + (t.subject ? '<span class="sub">' + esc(t.subject) + '</span>' : '') + '</td>' +
      '<td class="nw">' + (t.due_label ? '<span class="due' + (t.urgency === 'danger' ? ' danger' : '') + '">' + esc(t.due_label) + '</span>' : '<span class="muted">—</span>') + '</td>' +
      '<td class="nw">' + (t.op ? opButton(t.op) : t.link ? '<a class="btn btn-sm" href="' + esc(t.link) + '">查看</a>' : '') + '</td></tr>').join('') +
    '</tbody></table></div></section>';
}

export { TODO, renderTasks, vTodo };
