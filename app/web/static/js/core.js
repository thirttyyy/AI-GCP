/* ---------- helpers ---------- */
const $view = document.getElementById('view');
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const S = {me: null, users: [], view: 'todo', code: null, tab: 'overview', stage: '全部', scope: 'open', pid: null, proposal: null,
  flow: null, study: null, pack: null};

async function api(path, opts) {
  const o = Object.assign({credentials: 'same-origin', headers: {}}, opts || {});
  if (o.body && typeof o.body !== 'string') { o.body = JSON.stringify(o.body); o.headers['Content-Type'] = 'application/json'; }
  const r = await fetch(path, o);
  if (!r.ok) {
    let m = r.statusText;
    try { m = (await r.json()).detail || m; } catch (e) { /* not JSON */ }
    const err = new Error(m); err.status = r.status; throw err;
  }
  return r.json();
}
function toast(msg) {
  document.querySelectorAll('.toast').forEach(x => x.remove());      // one message at a time
  const t = document.createElement('div'); t.className = 'toast'; t.setAttribute('role', 'status'); t.textContent = msg;
  document.body.appendChild(t); setTimeout(() => t.remove(), 3200);
}
const md = iso => iso ? esc(iso.slice(5, 10)) : '—';
const ymd = iso => iso ? esc(iso.slice(0, 10)) : '—';
const hm = iso => iso ? esc(iso.slice(5, 16).replace('T', ' ')) : '—';

const IC = {
  ok: '<svg class="ic" aria-hidden="true" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="#1B7A43" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8.5l3 3 7-7"/></svg>',
  pending: '<svg class="ic" aria-hidden="true" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="#9A5B00" stroke-width="2"><circle cx="8" cy="8" r="5.5"/></svg>',
  warn: '<svg class="ic" aria-hidden="true" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="#9A5B00" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2.5l6 11H2l6-11z"/><path d="M8 7v3M8 12v.01"/></svg>',
  missing: '<svg class="ic" aria-hidden="true" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="#B42318" stroke-width="2" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg>',
  arrow: '<svg aria-hidden="true" width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="#9AA7B2" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3l5 5-5 5"/></svg>'
};
const GATE_TEXT = {ok: '通过', warn: '需关注', pending: '待完成', missing: '缺失'};

const STAGE_CLS = {'待受理': 'st-warn', '立项中': 'st-info', '实施中': 'st-accent', '结题中': 'st-muted', '已结题': 'st-muted', '已退回': 'st-danger'};
const STAGES = ['待受理', '立项中', '实施中', '结题中', '已结题', '已退回'];
const SUBJ_CLS = {'治疗中': 'st-accent', '随访中': 'st-accent', '筛选中': 'st-info', '已完成': 'st-ok', '已脱落': 'st-muted', '筛选失败': 'st-muted'};
const DOC_PILL = {'生效': 'pill-ok', '草稿': 'pill-muted', '待审': 'pill-info', '已替代': 'pill-muted', '缺失': 'pill-danger', '待签署': 'pill-warn'};
const MODE_TEXT = {readonly: '只读模式', plan: '计划模式', confirm: '确认写入模式'};
const stage = s => '<span class="st ' + (STAGE_CLS[s] || 'st-muted') + '">' + esc(s) + '</span>';
const src = s => s ? '<span class="src">' + esc(s) + '</span>' : '';
const tier = (t, label) => '<span class="tier tier-' + esc(t) + '">' + esc(label) + '</span>';
const actor = e => '<span class="actor ' + esc(e.actor_type) + '">' + esc(e.actor_type === 'ai_service' ? 'AI' : (e.actor_name || e.actor_id)) + '</span>';

function bar(n, total, cls) {
  const pct = total ? Math.max(0, Math.min(100, Math.round(n / total * 100))) : 0;
  return '<span class="bar' + (cls ? ' ' + cls : '') + '" role="img" aria-label="' + pct + '%"><i style="width:' + pct + '%"></i></span>';
}
function emptyCard(title, body, extra) {
  return '<section class="card empty"><h2>' + esc(title) + '</h2><p>' + esc(body) + '</p>' + (extra || '') + '</section>';
}

/* ---------- header ---------- */
function renderHeader() {
  const who = document.getElementById('who');
  who.innerHTML = S.users.map(u => '<option value="' + esc(u.id) + '"' + (u.id === S.me.user.id ? ' selected' : '') + '>' +
    esc(u.short) + ' · ' + esc(u.role_name) + '</option>').join('');
  const sel = document.getElementById('study-sel');
  sel.innerHTML = '<option value="">全部研究</option>' + S.me.studies.map(s =>
    '<option value="' + esc(s.code) + '">' + esc(s.code) + ' · ' + esc(s.short_title) + '</option>').join('');
  sel.value = S.view === 'study' && S.me.studies.some(s => s.code === S.code) ? S.code : '';
  const mode = document.getElementById('mode');
  mode.textContent = MODE_TEXT[S.me.permission_mode] || S.me.permission_mode;
  mode.hidden = false;
  document.getElementById('model-state').textContent = S.me.model_configured
    ? '已配置模型服务' : '本地规则模式 · 未连接模型';
  document.getElementById('who').disabled = !S.me.demo;
}
function markNav() {
  const v = S.view === 'study' || S.view === 'new-study' ? 'studies' : S.view === 'proposal' ? 'proposals' : S.view;
  document.querySelectorAll('#nav a').forEach(a => {
    if (a.dataset.v === v) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
}

const roleText = codes => codes.map(c => ({CRC: 'CRC', PI: 'PI', SUBI: 'Sub-I', DM: 'DM', CRA: 'CRA', PHARM: '药管', OFFICE: '机构办', EC_SEC: '伦理秘书'}[c] || c)).join(' / ');

/* ---------- 共用：提案状态、置信度、引用编号 ---------- */
const TIER_LABEL = {readonly: '只读', draft: '写草稿', submit: '对外提交'};
const URG = {danger: '紧急', warn: '预警', info: '提示'};
const URG_CLS = {danger: 'st-danger', warn: 'st-warn', info: 'st-info'};
const KIND_LABEL = {proposal: '提案', sae: 'SAE', visit: '访视窗口', query: 'Query', consent: '知情同意', startup: '研究启动', qc: '访视质控'};
const PSTATUS_PILL = {'草稿': 'pill-muted', '待审阅': 'pill-accent', '待签署': 'pill-accent', '已执行': 'pill-info', '已核验': 'pill-ok',
  '已拒绝': 'pill-danger', '已过期': 'pill-warn', '执行失败': 'pill-danger'};
const QSTATUS_PILL = {'待回复': 'pill-warn', '已回复': 'pill-info', '已关闭': 'pill-ok'};
const pstatus = s => '<span class="pill ' + (PSTATUS_PILL[s] || 'pill-muted') + '">' + esc(s) + '</span>';
const conf = c => {
  const n = {'高': 3, '中': 2, '低': 1}[c] || 0;
  return '<span class="conf" aria-label="置信度 ' + esc(c || '未知') + '">' + [1, 2, 3].map(i => '<i' + (i <= n ? ' class="on"' : '') + '></i>').join('') +
    '<b>' + esc(c || '—') + '</b></span>';
};
const REF_RE = /\[((?:AUD|[LVNPRAQDS])#[A-Za-z0-9][A-Za-z0-9.\-]*)\]/g;
const linkRefs = text => esc(text).replace(REF_RE, (m, ref) => '<button type="button" class="ref" data-ref="' + ref + '">[' + ref + ']</button>');
function exportText(text, labels) {                 // same rule as app/agent/steps.export_text
  let out = String(text || '').replace(/\s*\[((?:AUD|[LVNPRAQDS])#[A-Za-z0-9][A-Za-z0-9.\-]*)\]/g, (m, ref) => labels[ref] ? '（' + labels[ref] + '）' : '');
  return out.split('）（').join('；').split(/\s+/).join(' ').trim();
}
function diffHtml(a, b) {                           // character-level LCS diff: <del> removed, <ins> added
  a = String(a || ''); b = String(b || '');
  if (a.length * b.length > 400000) return '<ins>' + esc(b) + '</ins>';
  const n = a.length, m = b.length, w = m + 1, dp = new Uint16Array((n + 1) * w);
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
    dp[i * w + j] = a[i] === b[j] ? dp[(i + 1) * w + j + 1] + 1 : Math.max(dp[(i + 1) * w + j], dp[i * w + j + 1]);
  let i = 0, j = 0, out = '', mode = '', buf = '';
  const flush = () => { if (buf) out += mode ? '<' + mode + '>' + esc(buf) + '</' + mode + '>' : esc(buf); buf = ''; };
  const push = (md2, ch) => { if (md2 !== mode) { flush(); mode = md2; } buf += ch; };
  while (i < n && j < m) {
    if (a[i] === b[j]) { push('', a[i]); i++; j++; }
    else if (dp[(i + 1) * w + j] >= dp[i * w + j + 1]) { push('del', a[i]); i++; }
    else { push('ins', b[j]); j++; }
  }
  while (i < n) push('del', a[i++]);
  while (j < m) push('ins', b[j++]);
  flush();
  return out;
}

/* ---------- 弹窗 ---------- */
const $dlg = document.getElementById('dlg');
function openDialog(html) { $dlg.innerHTML = html; $dlg.showModal(); const f = $dlg.querySelector('textarea,input'); if (f) f.focus(); }
function closeDialog() { if ($dlg.open) $dlg.close(); }

function entryNote(e) {
  return '<p class="entry-note">' + IC.warn + '<span>' + esc((e && e.note) || '体验环境手工录入') + '</span></p>';
}

const F = (label, html, full) => '<label class="fld' + (full ? ' full' : '') + '"><span>' + label + '</span>' + html + '</label>';
const opts = (list, sel, blank) => (blank ? '<option value="">' + blank + '</option>' : '') + list.map(o => '<option' + (o === sel ? ' selected' : '') + '>' + esc(o) + '</option>').join('');

const fv = id => { const el = document.getElementById(id); return el ? el.value.trim() : ''; };

const VIEWS = Object.create(null);
function parse() {
  let parts;
  try { parts = decodeURIComponent(location.hash.slice(1)).split('/'); }
  catch { parts = ['todo']; }
  if (parts[0] === 'study' && parts[1]) { S.view = 'study'; S.code = parts[1]; S.tab = parts[2] || 'overview'; S.sub = parts[3] || null; }
  else if (parts[0] === 'proposal' && parts[1]) { S.view = 'proposal'; S.pid = parts[1]; S.code = null; }
  else if (VIEWS[parts[0]] && !['study', 'proposal'].includes(parts[0])) { S.view = parts[0]; S.code = null; }
  else { S.view = 'todo'; S.code = null; }
}
async function render(keepScroll) {
  markNav();
  const sel = document.getElementById('study-sel');
  if (S.view === 'study') sel.value = S.me.studies.some(s => s.code === S.code) ? S.code : '';
  else if (S.view !== 'audit' && S.view !== 'todo') sel.value = '';   // audit and todo keep the selection as their filter
  try { await VIEWS[S.view](); }
  catch (e) { $view.innerHTML = '<p class="err">加载失败：' + esc(e.message) + '。稍后刷新重试。</p>'; return; }
  if (!keepScroll) window.scrollTo(0, 0);
}

export {
  $dlg, $view, DOC_PILL, F, GATE_TEXT, IC, KIND_LABEL, QSTATUS_PILL, S, STAGES, SUBJ_CLS,
  TIER_LABEL, URG, URG_CLS, VIEWS, actor, api, bar, closeDialog, conf, diffHtml,
  emptyCard, entryNote, esc, exportText, fv, hm, linkRefs, md, openDialog, opts, parse,
  pstatus, render, renderHeader, roleText, src, stage, tier, toast, ymd,
};
