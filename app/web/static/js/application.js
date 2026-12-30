import { $view, IC, S, api, emptyCard, esc, renderHeader, toast } from './core.js';
import { watchJob } from './jobs.js';

const APPLY_FIELDS = [['title', '研究名称', 'full'], ['short_title', '简称'], ['sponsor', '申办方'], ['sponsor_protocol_no', '申办方方案编号'],
  ['phase', '期别'], ['study_type', '研究类型', 'select'], ['indication', '适应症'], ['department', '承担科室'], ['pi_name', '主要研究者'],
  ['target', '目标例数', 'num'], ['protocol_version', '方案版本'], ['hgr_required', '涉及人类遗传资源（国际合作 / 出境）', 'check']];
const DOC_KINDS = ['方案', '知情同意书', '研究者手册', '临床试验批准文件', '注册检验报告', '保险证明', '病例报告表样稿', '研究者资质', '合同', '人遗材料', '其他'];
const REQUIRED_KINDS = ['方案', '知情同意书', '研究者手册', '临床试验批准文件', '保险证明', '病例报告表样稿'];
const CERTS = ['GCP', '简历', '执业证书'];
const fmtSize = n => n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB';
const EXT_TAG = {'.pdf': 'PDF', '.docx': 'DOCX', '.txt': 'TXT', '.md': 'MD'};

function readBase64(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(',', 2)[1] || '');
    r.onerror = () => reject(new Error('无法读取文件'));
    r.readAsDataURL(file);
  });
}
async function uploadFiles(fileList, onRow) {
  for (const f of fileList) {
    const tmp = {id: 'tmp-' + Math.random().toString(36).slice(2), name: f.name, size: f.size, pending: true};
    onRow(tmp, null);
    try {
      if (f.size > 10 * 1048576) throw new Error('文件超过 10 MB');
      const up = await api('/api/uploads', {method: 'POST', body: {name: f.name, data: await readBase64(f)}});
      onRow(tmp, up);
    } catch (err) { onRow(tmp, {id: tmp.id, name: f.name, size: f.size, error: err.message}); }
  }
}
function teamNames() {
  return S.users.filter(u => S.apply.team[u.id]).map(u => u.name)
    .concat((S.apply.inv || []).map(x => x.name.trim()).filter(Boolean));
}
function fileRow(u, i, opts) {
  opts = opts || {};
  if (u.pending) return '<li class="frow pending"><span class="ftag">…</span><div class="fmain"><b>' + esc(u.name) + '</b><span class="sub">上传并提取文字中…</span></div></li>';
  if (u.error) return '<li class="frow bad"><span class="ftag">!</span><div class="fmain"><b>' + esc(u.name) + '</b><span class="sub err">' + esc(u.error) + '</span></div>' +
    (opts.removable ? '<button type="button" class="btn-link" data-frm="' + i + '">移除</button>' : '') + '</li>';
  const els = Object.entries(u.elements || {}).filter(([k]) => !['person', 'cert'].includes(k));
  const qual = u.kind === '研究者资质';
  const names = opts.team || teamNames();
  const meta = u.meta || {};
  const person = meta.person || (u.elements.person || {}).value || '';
  const cert = meta.cert || (u.elements.cert || {}).value || '';
  return '<li class="frow' + (u.ok ? '' : ' warn') + '"><span class="ftag">' + esc(EXT_TAG[u.ext] || 'FILE') + '</span><div class="fmain">' +
    '<b>' + esc(u.name) + '</b><span class="sub">' + fmtSize(u.size) + ' · ' + (u.ok ? IC.ok + ' ' : IC.warn + ' ') + esc(u.note) + '</span>' +
    (els.length ? '<span class="chips">' + els.map(([k, v]) => '<span class="chip" title="' + esc(v.quote) + '">' + esc(v.label) + ' <b>' + esc(v.value) + '</b><i>' + esc(v.by) + '</i></span>').join('') + '</span>' : '') +
    '</div><div class="fctl">' +
      '<label class="sr" for="fk' + i + '">类别</label><select id="fk' + i + '" data-fkind="' + i + '">' + DOC_KINDS.map(k => '<option' + (k === u.kind ? ' selected' : '') + '>' + k + '</option>').join('') + '</select>' +
      '<label class="sr" for="fv' + i + '">版本</label><input type="text" id="fv' + i + '" data-fver="' + i + '" value="' + esc(u.version || '') + '" placeholder="版本" class="fver">' +
      (qual ? '<select data-fperson="' + i + '" aria-label="持证人"><option value="">持证人…</option>' + names.map(n => '<option' + (n === person ? ' selected' : '') + '>' + esc(n) + '</option>').join('') + '</select>' +
        '<select data-fcert="' + i + '" aria-label="证书类型"><option value="">证书类型…</option>' + CERTS.map(c => '<option' + (c === cert ? ' selected' : '') + '>' + c + '</option>').join('') + '</select>' : '') +
      (opts.draftable && u.kind === '方案' && u.ok ? '<button type="button" class="btn btn-sm" data-fdraft="' + i + '">用它起草申请表</button>' : '') +
      (opts.removable ? '<button type="button" class="btn-link" data-frm="' + i + '">移除</button>' : '') +
    '</div></li>';
}
async function vNewStudy() {
  if (!S.me.can_apply) {
    $view.innerHTML = emptyCard('立项申请由研究团队提交', '请切换到 CRC 或 PI 身份。机构办在「我的待办」里审阅 AI 生成的受理提案。', '<a class="btn" href="#studies">返回研究列表</a>');
    return;
  }
  S.apply = {files: [], case: null, team: {[S.me.user.id]: S.me.user.role}, inv: [], drafted: {}, draftedFrom: ''};
  const cases = (await api('/api/cases')).cases;
  const field = ([k, label, kind]) => {
    if (kind === 'select') return '<label class="fld"><span>' + label + '</span><select id="f-' + k + '"><option>药物</option><option>器械</option></select></label>';
    if (kind === 'check') return '<label class="fld chk"><input type="checkbox" id="f-' + k + '"><span>' + label + '</span></label>';
    return '<label class="fld' + (kind === 'full' ? ' full' : '') + '"><span>' + label + '</span><input type="text" id="f-' + k + '"' + (kind === 'num' ? ' inputmode="numeric"' : '') + ' autocomplete="off"><span class="fsrc" id="src-' + k + '"></span></label>';
  };
  $view.innerHTML = '<nav class="crumbs" aria-label="位置"><a href="#studies">研究</a>' + IC.arrow + '<span>新建立项申请</span></nav>' +
    '<div class="pagehead"><div style="max-width:760px"><h1>新建立项申请</h1><p>上传申请材料并填写申请表。提交后 AI 先抽取关键要素、做规则核查与知情同意书伦理要点预检，再起草形式审查意见，生成受理提案交机构办审阅。AI 不替任何人受理。</p></div></div>' +
    '<div class="cols"><div class="col-main">' +
      '<section class="card"><div class="card-h"><h2>申请材料</h2><span class="side">PDF、DOCX、TXT、MD · 单个不超过 10 MB</span></div>' +
        '<label class="drop" id="drop"><input type="file" id="files" multiple accept=".pdf,.docx,.txt,.md"><b>选择文件</b>或拖到这里' +
          '<span class="sub">扫描件没有文字层，AI 读不了内容，会提示你；旧版 .doc 请另存为 .docx</span></label>' +
        '<ul class="flist" id="flist"></ul><div id="req"></div>' +
        '<p class="privacy">' + IC.warn + '<span>仅限虚构示例。原件保存在本服务器。' + (S.me.model_configured ? '处理时正文会发送给' + esc(S.me.endpoint_label) + '。' : '当前仅运行本地规则。启用模型后，预审会把正文发往配置的服务。') + '</span></p></section>' +
      '<section class="card"><div class="card-h"><h2>申请表</h2><span class="side">缺必要参数会被规则判为阻断项 · 上传方案后可让 AI 起草</span></div>' +
        '<div class="form-grid">' + APPLY_FIELDS.map(field).join('') + '</div></section>' +
      '<div class="pact"><button type="button" class="btn btn-primary" data-act="apply">提交立项申请</button><a class="btn" href="#studies">取消</a></div></div>' +
    '<aside class="col-side" aria-label="团队与示例">' +
      (cases.length ? '<section class="card case"><div class="card-h"><h2>示例案例</h2><span class="side">虚构材料</span></div>' + cases.map(c =>
        '<b>' + esc(c.title) + '</b><p class="muted" style="margin:6px 0 10px;font-size:13px">' + esc(c.summary) + '</p>' +
        '<button type="button" class="btn btn-sm" data-case="' + esc(c.key) + '">载入这套材料（' + c.files + ' 份）</button>').join('') +
        '<p class="muted" style="margin:10px 0 0;font-size:12px">载入后与自己上传的文件走同一条流程，可以逐个查看、修改类别或移除。</p></section>' : '') +
      '<section class="card" id="team-card"></section>' +
      '<section class="card"><div class="card-h"><h2>提交之后</h2></div><ol class="howto"><li>AI 读取材料（只读，留痕）</li><li>关键要素抽取：方案例数、知情同意书引用的方案版本等，规则优先，抽不到的交给模型并核对原句</li><li>规则核查：缺方案 / 知情同意书、方案编号重复、必要参数缺失为阻断项</li><li>模型按 8 项要点预检知情同意书，判为「充分」须附可逐字核对的原文</li><li>生成受理提案，机构办审阅、修改意见并电子签名后，系统在 CTMS 创建研究</li></ol></section></aside></div>';
  renderTeam(); renderFiles();
}
function renderTeam() {
  const roles = {PI: 'PI', SUBI: 'Sub-I', CRC: 'CRC'};
  const pool = S.users.filter(u => roles[u.role]);
  document.getElementById('team-card').innerHTML = '<div class="card-h"><h2>研究团队</h2><span class="side">资质核查按团队成员进行</span></div>' +
    '<h3 class="label-h" style="margin:0 0 6px">系统账号</h3><ul class="rows">' +
    pool.map(u => '<li><label class="ack" style="margin:0"><input type="checkbox" data-team="' + esc(u.id) + '" data-role="' + esc(u.role) + '"' + (S.apply.team[u.id] ? ' checked' : '') +
      (u.id === S.me.user.id ? ' disabled' : '') + '><span class="pill pill-muted" style="min-width:52px;justify-content:center">' + esc(roles[u.role]) + '</span> ' + esc(u.name) +
      (u.id === S.me.user.id ? ' <span class="muted">（申请人）</span>' : '') + '</label></li>').join('') + '</ul>' +
    '<h3 class="label-h" style="margin:14px 0 6px">其他研究者 <span class="muted" style="font-weight:400">（没有系统账号；用于资质文件归属与核查）</span></h3>' +
    '<ul class="rows inv">' + S.apply.inv.map((x, i) => '<li><select data-invrole="' + i + '" aria-label="角色"><option value="PI"' + (x.role === 'PI' ? ' selected' : '') + '>PI</option><option value="SUBI"' + (x.role === 'SUBI' ? ' selected' : '') + '>Sub-I</option></select>' +
      '<input type="text" data-invname="' + i + '" value="' + esc(x.name) + '" placeholder="姓名" aria-label="姓名" maxlength="20"><button type="button" class="btn-link" data-invdel="' + i + '">移除</button></li>').join('') + '</ul>' +
    '<button type="button" class="btn btn-sm" data-invadd="1">添加研究者</button>';
}
function renderFiles() {
  const box = document.getElementById('flist');
  if (!box) return;
  box.innerHTML = S.apply.files.map((u, i) => fileRow(u, i, {removable: true, draftable: true})).join('');
  const kinds = S.apply.files.filter(u => !u.error && !u.pending).map(u => u.kind);
  const lack = REQUIRED_KINDS.filter(k => !kinds.includes(k));
  document.getElementById('req').innerHTML = S.apply.files.length ? '<p class="req">' + (lack.length ? IC.warn + ' 还缺：' + esc(lack.join('、')) + '（缺方案或知情同意书会被判为阻断项）'
    : IC.ok + ' 必需材料齐全') + '</p>' : '';
}
function fillApplication(a) {
  APPLY_FIELDS.forEach(([k, , kind]) => {
    const el = document.getElementById('f-' + k);
    if (!el) return;
    if (kind === 'check') el.checked = !!a[k]; else el.value = a[k] == null ? '' : a[k];
  });
}
async function loadCase(key, btn) {
  const form = S.apply;
  const submit = $view.querySelector('[data-act="apply"]');
  if (form.loading || submit.disabled) return;
  form.loading = submit.disabled = true;
  btn.disabled = true; btn.textContent = '载入中…';
  try {
    const r = await api('/api/cases/' + encodeURIComponent(key) + '/load', {method: 'POST'});
    if (form !== S.apply || !btn.isConnected) return;
    S.apply.case = r.case.key; S.apply.caseApp = r.application;
    S.apply.team = {[S.me.user.id]: S.me.user.role}; S.apply.inv = [];
    r.team.forEach(m => { S.apply.team[m.user] = m.role; });
    // Keep the list object used by any concurrent manual uploads.
    const manual = form.files.filter(u => !(u.source || '').startsWith('示例案例'));
    form.files.splice(0, form.files.length, ...manual, ...r.uploads);
    fillApplication(r.application); renderTeam(); renderFiles();
    btn.textContent = '已载入';
  } catch (err) {
    if (form !== S.apply || !btn.isConnected) return;
    btn.disabled = false; btn.textContent = '重新载入'; toast('载入失败：' + err.message);
  } finally {
    form.loading = submit.disabled = false;
  }
}
async function submitApply(btn) {
  if (S.apply.loading) return;
  const body = {};
  APPLY_FIELDS.forEach(([k, , kind]) => {
    const el = document.getElementById('f-' + k);
    body[k] = kind === 'check' ? el.checked : el.value.trim();
  });
  if (!body.title) { toast('请填写研究名称'); return; }
  if (S.apply.files.some(u => u.pending)) { toast('还有文件在上传，请稍候'); return; }
  if (S.apply.files.some(u => u.error)) { toast('请先移除上传失败的文件，按需重新上传'); return; }
  const ready = S.apply.files;
  if (!ready.length && !confirm('没有上传任何材料，规则会判为阻断项。仍然提交吗？')) return;
  body.files = ready.map(u => ({upload_id: u.id, kind: u.kind, version: u.version || '', status: u.status || null, meta: u.meta || {}}));
  body.team = Object.entries(S.apply.team).map(([user, role]) => ({user, role}));
  body.investigators = S.apply.inv.filter(x => x.name.trim()).map(x => ({name: x.name.trim(), role: x.role}));
  body.drafted_from = S.apply.draftedFrom || '';
  body.case = S.apply.case || '';
  if (S.apply.caseApp) { body.hgr_reason = S.apply.caseApp.hgr_reason || ''; body.startup_target_weeks = S.apply.caseApp.startup_target_weeks || 16; }
  btn.disabled = true;
  let r;
  try { r = await api('/api/studies/apply', {method: 'POST', body}); }
  catch (err) { btn.disabled = false; toast('提交失败：' + err.message); return; }
  watchJob(r.job, {running: 'AI 正在预审立项申请', done: '预审完成，受理提案已送机构办', failed: '预审没有完成',
    note: '要素抽取与规则核查优先用代码；伦理要点由模型预检，原文逐字核对。结果是建议，受理由机构办决定。',
    link: job => ['#study/' + encodeURIComponent(job.result.study || r.study), '查看申请'],
    onDone: async job => { S.me = await api('/api/me'); renderHeader(); location.hash = '#study/' + encodeURIComponent((job.result && job.result.study) || r.study); }});
}
function fileEdit(list, t) {                      // shared by the application form and the supplement dialog
  const i = Number(t.dataset.fkind ?? t.dataset.fver ?? t.dataset.fperson ?? t.dataset.fcert);
  const u = list[i]; if (!u) return false;
  if (t.dataset.fkind != null) { u.kind = t.value; u.meta = {}; return true; }
  if (t.dataset.fver != null) { u.version = t.value.trim(); return false; }
  u.meta = Object.assign({}, u.meta);
  if (t.dataset.fperson != null) u.meta.person = t.value;
  if (t.dataset.fcert != null) u.meta.cert = t.value;
  return false;
}

async function startAppDraft(i, btn) {
  const u = S.apply.files[i]; if (!u) return;
  btn.disabled = true;
  let r;
  try { r = await api('/api/uploads/' + encodeURIComponent(u.id) + '/application-draft', {method: 'POST'}); }
  catch (err) { btn.disabled = false; toast('无法开始：' + err.message); return; }
  watchJob(r.job, {running: 'AI 正在用「' + u.name + '」起草申请表', done: '申请表草稿已填入', failed: '没有起草成功',
    note: '规则先取（研究名称、申办方、方案编号、版本、例数）；规则取不到的才交给模型，值必须出现在逐字核对的原句里。',
    onDone: job => { btn.disabled = false; applyDraft(job.result); }});
}
function applyDraft(res) {
  const fields = res.fields || {};
  let filled = 0, diff = 0, same = 0;
  S.apply.draftedFrom = res.upload;
  Object.entries(fields).forEach(([k, f]) => {
    const el = document.getElementById('f-' + k), srcEl = document.getElementById('src-' + k);
    if (!el) return;
    const cur = el.value.trim(), value = String(f.value);
    const chip = '<span class="by by-' + esc(f.by) + '" title="' + esc(f.quote) + '">' + esc(f.by) + '</span> <span class="muted" title="' + esc(f.quote) + '">原文：' + esc(f.quote.slice(0, 40)) + (f.quote.length > 40 ? '…' : '') + '</span>';
    if (!cur || S.apply.drafted[k] === cur) { el.value = value; S.apply.drafted[k] = value; filled++; if (srcEl) srcEl.innerHTML = chip; }
    else if (cur === value) { same++; if (srcEl) srcEl.innerHTML = chip + ' <span class="muted">与已填写的一致</span>'; }
    else { diff++; if (srcEl) srcEl.innerHTML = '<span class="warn-t">方案中为「' + esc(value) + '」</span> <button type="button" class="btn-link" data-adopt="' + esc(k) + '" data-v="' + esc(value) + '">采用</button>'; }
  });
  if (fields.title && !document.getElementById('f-short_title').value.trim()) {
    const t = String(fields.title.value).replace(/的.*$/, '').slice(0, 30);
    document.getElementById('f-short_title').value = t; S.apply.drafted.short_title = t;
  }
  toast('已填入 ' + filled + ' 项' + (same ? '，' + same + ' 项与已填写的一致' : '') + (diff ? '，' + diff + ' 项与已填写的不同，请看字段下方提示' : '') + (res.missing && res.missing.length ? '；没找到：' + res.missing.join('、') : '') + (res.error ? '（' + res.error + '）' : ''));
}

function addUploads(fileList, list, rerender) {
  // The file input and drag data can be cleared before the second upload starts.
  uploadFiles(Array.from(fileList), (tmp, up) => {
    const i = list.indexOf(tmp);
    if (up == null) list.push(tmp); else if (i >= 0) list[i] = up; else list.push(up);
    rerender();
  });
}

export {
  addUploads, fileEdit, fileRow, fmtSize, loadCase, renderFiles, renderTeam,
  startAppDraft, submitApply, vNewStudy,
};
