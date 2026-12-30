// AI-GCP: hash routes and delegated events. UI helpers adapted from allMessAI.
import {
  addUploads, fileEdit, loadCase, renderFiles, renderTeam, startAppDraft, submitApply,
  vNewStudy,
} from './js/application.js';
import { runAsk, vAudit } from './js/audit.js';
import {
  $dlg, $view, S, VIEWS, api, closeDialog, diffHtml, esc, exportText, parse, render,
  renderHeader, toast,
} from './js/core.js';
import { entryDialog, entrySave } from './js/entry.js';
import { GUIDE, vGuide } from './js/guide.js';
import { TODO, renderTasks, vTodo } from './js/inbox.js';
import { $job, startDraft } from './js/jobs.js';
import { acceptDialog, closeQueryDialog, proposalAct, rejectDialog, vProposal, vProposals } from './js/proposals.js';
import { saeFields, startSaeDraft, susarText } from './js/safety.js';
import { confirmSchedule, extractSchedule, renderSched } from './js/schedule.js';
import { vSettings } from './js/settings.js';
import { highlightInDoc, openDoc, renderSup, startupDialog, startupPost } from './js/startup.js';
import { vStudies, vStudy } from './js/studies.js';
import { VISIT_FILTER, openVisit, startQc } from './js/visits.js';

/* ---------- router ---------- */
Object.assign(VIEWS, {todo: vTodo, studies: vStudies, study: vStudy, proposals: vProposals, proposal: vProposal, audit: vAudit, settings: vSettings,
  'new-study': vNewStudy, guide: vGuide});
async function switchUser(id) {
  const prev = S.me.user;
  S.askLast = null;  // Never reuse another role’s audit answer.
  S.me = await api('/api/session', {method: 'POST', body: {user_id: id}});
  renderHeader();
  if (S.view === 'study' && !S.me.studies.some(s => s.code === S.code)) {
    toast('已切换为 ' + S.me.user.short + '。该身份不在这个研究团队中，已返回研究列表');
    location.hash = '#studies';
    return;
  }
  toast('已切换为 ' + S.me.user.short + '（' + S.me.user.role_name + '）');
  if (prev.id !== S.me.user.id) render(true);
}

window.addEventListener('hashchange', () => { parse(); render(false); });
document.addEventListener('input', e => {
  if (e.target.id === 'tq') { TODO.q = e.target.value; renderTasks(); return; }
  if (e.target.dataset.sch != null) { const r = S.sched.rows[Number(e.target.dataset.sch)]; if (r) r[e.target.dataset.k] = e.target.value; return; }
  if (e.target.dataset.invname != null) { const x = S.apply.inv[Number(e.target.dataset.invname)]; if (x) x.name = e.target.value; return; }
  if (e.target.id === 'ptext' && S.proposal) {
    const v = e.target.value, p = S.proposal;
    document.getElementById('pexport').textContent = exportText(v, p.ref_labels || {});
    const box = document.getElementById('pdiff');
    box.hidden = v.trim() === p.ai_text;
    if (!box.hidden) document.getElementById('pdiff-body').innerHTML = diffHtml(p.ai_text, v.trim());
  }
});

document.addEventListener('dragover', e => { if (e.target.closest('.drop')) { e.preventDefault(); e.target.closest('.drop').classList.add('over'); } });
document.addEventListener('dragleave', e => { const d = e.target.closest('.drop'); if (d) d.classList.remove('over'); });
document.addEventListener('drop', e => {
  const d = e.target.closest('.drop'); if (!d) return;
  e.preventDefault(); d.classList.remove('over');
  if (d.querySelector('#files')) addUploads(e.dataTransfer.files, S.apply.files, renderFiles);
  else if (d.querySelector('#supfiles')) addUploads(e.dataTransfer.files, S.sup.files, renderSup);
});
document.addEventListener('change', e => {
  if (e.target.id === 'files') { addUploads(e.target.files, S.apply.files, renderFiles); e.target.value = ''; return; }
  if (e.target.id === 'supfiles') { addUploads(e.target.files, S.sup.files, renderSup); e.target.value = ''; return; }
  if (e.target.dataset.team) {
    if (e.target.checked) S.apply.team[e.target.dataset.team] = e.target.dataset.role; else delete S.apply.team[e.target.dataset.team];
    renderFiles(); return;
  }
  if (['fkind', 'fver', 'fperson', 'fcert'].some(k => e.target.dataset[k] != null)) {
    const inDialog = !!e.target.closest('dialog');
    if (fileEdit(inDialog ? S.sup.files : S.apply.files, e.target)) { if (inDialog) renderSup(); else renderFiles(); }
    return;
  }
  if (e.target.id === 'ack') { const b = $dlg.querySelector('[data-dlg="accept"]'); if (b) b.disabled = !e.target.checked; return; }
  if (e.target.dataset.invrole != null) { const x = S.apply.inv[Number(e.target.dataset.invrole)]; if (x) x.role = e.target.value; return; }
  if (e.target.dataset.invname != null) { renderFiles(); return; }
  if (e.target.dataset.sf != null && S.proposal) {
    const t = susarText(Object.assign({}, S.proposal.fields, saeFields())), box = document.getElementById('susar');
    if (box) { box.hidden = !t; box.querySelector('span').textContent = t; }
    return;
  }
  if (e.target.id === 'who') switchUser(e.target.value).catch(err => { renderHeader(); toast('切换失败：' + err.message); });
  if (e.target.id === 'study-sel') {
    const v = e.target.value;
    if (S.view === 'audit') render(true);
    else if (S.view === 'todo') renderTasks();
    else location.hash = v ? '#study/' + encodeURIComponent(v) : '#studies';
  }
});
document.addEventListener('submit', e => {
  if (e.target.id === 'askform') { e.preventDefault(); runAsk(document.getElementById('askq').value); }
});
document.addEventListener('click', async e => {
  const t = e.target.closest('[data-ent],[data-schadd],[data-schdel],[data-schext],[data-schok],[data-entsave],[data-fdraft],[data-adopt],[data-invadd],[data-invdel],[data-sae],[data-saeblank],[data-saetpl],[data-askq],[data-guide],[data-reset],[data-cacheclear],[data-stage],#probe,[data-op],[data-scope],[data-pact],[data-dlg],[data-jobclose],button.ref,[data-sact],[data-doc],[data-act],[data-tcat],[data-turg],[data-tlayout],[data-case],[data-frm],[data-casefile],[data-hlq],[data-visit],[data-qcvisit],[data-qcbatch],[data-vf],[data-rreset]');
  if (!t) return;
  if (t.dataset.ent) { t.dataset.ent === 'ae-safety' ? entryDialog('ae', {fromSafety: true}) : entryDialog(t.dataset.ent); return; }
  if (t.dataset.entsave) { entrySave(t.dataset.entsave, t); return; }
  if (t.dataset.dlg === 'backvisit') { openVisit(S.curVisit.id); return; }
  if (t.dataset.schadd) { const last = S.sched.rows[S.sched.rows.length - 1]; S.sched.rows.push({label: '', day: last ? Number(last.day) + 7 : 1, before: 0, after: 0}); renderSched(); return; }
  if (t.dataset.schdel) { S.sched.rows.splice(Number(t.dataset.schdel), 1); renderSched(); return; }
  if (t.dataset.schext) { extractSchedule(t); return; }
  if (t.dataset.schok) { confirmSchedule(t); return; }
  if (t.dataset.fdraft) { startAppDraft(Number(t.dataset.fdraft), t); return; }
  if (t.dataset.adopt) {
    const el = document.getElementById('f-' + t.dataset.adopt); el.value = t.dataset.v; S.apply.drafted[t.dataset.adopt] = t.dataset.v;
    document.getElementById('src-' + t.dataset.adopt).innerHTML = '<span class="muted">已采用方案中的值</span>'; return;
  }
  if (t.dataset.invadd) { S.apply.inv.push({name: '', role: S.apply.inv.some(x => x.role === 'PI') ? 'SUBI' : 'PI'}); renderTeam(); return; }
  if (t.dataset.invdel) { S.apply.inv.splice(Number(t.dataset.invdel), 1); renderTeam(); renderFiles(); return; }
  if (t.dataset.sae) { startSaeDraft(t.dataset.sae, false); return; }
  if (t.dataset.saeblank) { startSaeDraft(t.dataset.saeblank, true); return; }
  if (t.dataset.saetpl) { const ta = document.getElementById('ptext'); ta.value = (S.proposal.extra || {}).template_text || ''; ta.dispatchEvent(new Event('input', {bubbles: true})); return; }
  if (t.dataset.askq) { document.getElementById('askq').value = t.dataset.askq; runAsk(t.dataset.askq); return; }
  if (t.dataset.guide) {
    const [gi, i] = t.dataset.guide.split(':').map(Number), st = GUIDE[gi].steps[i];
    if (st[1] !== S.me.user.id) {
      S.me = await api('/api/session', {method: 'POST', body: {user_id: st[1]}}); renderHeader();
      toast('已切换为 ' + S.me.user.short + '（' + S.me.user.role_name + '）');
    }
    if (location.hash === st[2]) render(false); else location.hash = st[2];
    return;
  }
  if (t.dataset.reset) {
    const word = prompt('将清空全部业务数据、稽查轨迹与上传的原件，重新导入示例数据。输入「重置」确认：');
    if (word == null) return;
    t.disabled = true;
    try {
      const r = await api('/api/settings/reset', {method: 'POST', body: {confirm: word.trim()}});
      const note = r.skipped_originals ? '。' + r.skipped_originals + ' 份原件已变化或无法删除，请核查上传目录' : '';
      toast('演示数据已重置：' + r.counts.studies + ' 个研究、' + r.counts.subjects + ' 名受试者' + note);
      S.me = await api('/api/me');
      renderHeader();
      location.hash = '#todo';
      render(false);
    }
    catch (err) { t.disabled = false; toast('重置失败：' + err.message); }
    return;
  }
  if (t.dataset.cacheclear) {
    try { const r = await api('/api/settings/cache/clear', {method: 'POST'}); toast('已清空 ' + r.cleared + ' 条缓存'); render(true); }
    catch (err) { toast('清空失败：' + err.message); }
    return;
  }
  if (t.dataset.visit) { openVisit(t.dataset.visit); return; }
  if (t.dataset.rreset) {
    const [study, rule] = t.dataset.rreset.split('|');
    try { await api('/api/rules/' + encodeURIComponent(study) + '/' + encodeURIComponent(rule) + '/reset', {method: 'POST'}); toast('已恢复 ' + rule + '，留痕已写入稽查轨迹'); render(true); }
    catch (err) { toast('恢复失败：' + err.message); }
    return;
  }
  if (t.dataset.qcvisit) {
    const v = (S.visits && S.visits.visits.find(x => String(x.id) === t.dataset.qcvisit)) || {};
    startQc('/api/visits/' + encodeURIComponent(t.dataset.qcvisit) + '/qc', (v.subject ? v.subject + ' ' + v.name : '访视'), t.dataset.qcvisit); return;
  }
  if (t.dataset.qcbatch) { startQc('/api/studies/' + encodeURIComponent(t.dataset.qcbatch) + '/qc', t.dataset.qcbatch + ' 近期完成的访视', null); return; }
  if (t.dataset.vf) { VISIT_FILTER.f = t.dataset.vf; render(true); return; }
  if (t.dataset.tcat) { TODO.cat = t.dataset.tcat; renderTasks(); return; }
  if (t.dataset.turg) { TODO.urg = t.dataset.turg; renderTasks(); return; }
  if (t.dataset.tlayout) {
    TODO.layout = t.dataset.tlayout;
    try { localStorage.setItem('aigcp.todoLayout', TODO.layout); } catch (err) { /* storage unavailable */ }
    document.querySelectorAll('[data-tlayout]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.tlayout === TODO.layout)));
    renderTasks(); return;
  }
  if (t.dataset.sact) { startupDialog(t.dataset.sact); return; }
  if (t.dataset.doc) { openDoc(t.dataset.doc, t.dataset.hl); return; }
  if (t.dataset.case) { loadCase(t.dataset.case, t); return; }
  if (t.dataset.frm) { S.apply.files.splice(Number(t.dataset.frm), 1); renderFiles(); return; }
  if (t.dataset.casefile) {
    t.disabled = true;
    try {
      const up = await api('/api/cases/' + encodeURIComponent(S.flow.case) + '/files/' + encodeURIComponent(t.dataset.casefile) + '?study=' + encodeURIComponent(S.study.code), {method: 'POST'});
      S.sup.files.push(up); renderSup();
    } catch (err) { t.disabled = false; toast('载入失败：' + err.message); }
    return;
  }
  if (t.dataset.hlq) { highlightInDoc(t.dataset.hlq); return; }
  if (t.dataset.dlg === 'meta') {
    const meta = {};
    $dlg.querySelectorAll('[data-meta]').forEach(x => { meta[x.dataset.meta] = x.value.trim(); });
    try {
      await api('/api/documents/' + S.doc.id + '/meta', {method: 'POST', body: {meta, note: document.getElementById('metanote').value}});
      closeDialog(); toast('要素已修正，门禁已按新值重新计算'); render(true);
    } catch (err) { toast('保存失败：' + err.message); }
    return;
  }
  if (t.dataset.act === 'apply') { submitApply(t); return; }
  if (t.dataset.dlg === 'sact') {
    const dec = $dlg.querySelector('input[name="dec"]:checked');
    t.disabled = true;
    startupPost('/startup/' + encodeURIComponent(t.dataset.key), {decision: dec ? dec.value : '', note: document.getElementById('snote').value},
      r => r.stage === '实施中' ? '研究已进入实施：' + r.text : '已记录：' + r.text);
    return;
  }
  if (t.dataset.dlg === 'material') {
    const ready = S.sup.files.filter(u => !u.error && !u.pending);
    if (!ready.length) { toast(S.sup.files.some(u => u.pending) ? '文件还在上传，请稍候' : '请先选择补正文件'); return; }
    t.disabled = true;
    const note = document.getElementById('snote').value, done = [];
    for (const u of ready) {
      try {
        const r = await api('/api/studies/' + encodeURIComponent(S.study.code) + '/materials', {method: 'POST',
          body: {upload_id: u.id, kind: u.kind, version: u.version || '', meta: u.meta || {}, note}});
        done.push(...r.changes);
      } catch (err) { toast('「' + u.name + '」提交失败：' + err.message); t.disabled = false; break; }
    }
    if (done.length) { closeDialog(); toast('已补正：' + done.join('；')); S.me = await api('/api/me'); renderHeader(); render(true); }
    return;
  }
  if (t.dataset.dlg === 'params') {
    t.disabled = true;
    startupPost('/materials', {params: {target: document.getElementById('ptarget').value.trim(), protocol_version: document.getElementById('pver').value.trim()}},
      r => '已修正：' + r.changes.join('；'));
    return;
  }
  if (t.dataset.stage) { S.stage = t.dataset.stage; render(true); return; }
  if (t.dataset.scope) { S.scope = t.dataset.scope; render(true); return; }
  if (t.dataset.jobclose) { $job.hidden = true; return; }
  if (t.dataset.op === 'draft_reply') { startDraft(t.dataset.target); return; }
  if (t.dataset.op === 'draft_sae') { startSaeDraft(t.dataset.target, false); return; }
  if (t.dataset.op === 'close_query') { closeQueryDialog(t.dataset.target); return; }
  if (t.classList.contains('ref') && t.dataset.ref.startsWith('D#')) { openDoc(t.dataset.ref.slice(2)); return; }
  if (t.classList.contains('ref')) {
    const li = document.querySelector('[data-evref="' + CSS.escape(t.dataset.ref) + '"]');
    if (li) { li.scrollIntoView({behavior: 'smooth', block: 'center'}); li.classList.add('hl'); setTimeout(() => li.classList.remove('hl'), 1600); }
    else toast('这个编号不在本条提案的证据里');
    return;
  }
  if (t.dataset.pact === 'accept') { acceptDialog(); return; }
  if (t.dataset.pact === 'reject') { rejectDialog(); return; }
  if (t.dataset.pact === 'restore') {
    const ta = document.getElementById('ptext'); ta.value = S.proposal.ai_text; ta.dispatchEvent(new Event('input', {bubbles: true})); return;
  }
  if (t.dataset.pact === 'route') { proposalAct({op: 'route'}, () => '已提交审批'); return; }
  if (t.dataset.dlg === 'cancel') { closeDialog(); return; }
  if (t.dataset.dlg === 'accept') {
    t.disabled = true;
    proposalAct({op: 'accept', ack: true, text: document.getElementById('ptext').value.trim(), fields: S.pendingFields || undefined},
      p => p.action_key === 'sae.report' ? (p.status === '待签署' ? '已核对，已提交主要研究者判断并签署' : p.status === '已核验' ? 'SAE 报告已签署并写入安全报告记录，回读核验通过' : '当前状态：' + p.status)
        : p.status === '待签署' && p.action_key === 'query.send' ? '已确认，已转 DM / CRA 签发'
        : p.status !== '已核验' ? '已确认，当前状态：' + p.status
        : p.action_key === 'study.create' ? '已受理：研究 ' + p.final.study_code + ' 已在 CTMS 创建，回读核验通过'
        : p.action_key === 'query.send' ? '已在 EDC 发出 ' + p.final.query_code + '，回读核验通过' : '已写入 EDC，回读核验通过');
    return;
  }
  if (t.dataset.dlg === 'reject') {
    const reason = document.getElementById('reason').value.trim();
    if (!reason) { toast('请写明拒绝原因'); return; }
    proposalAct({op: 'reject', reason}, p => p.action_key === 'study.create' ? '已退回申请，原因已留痕' : '已拒绝，原因已留痕');
    return;
  }
  if (t.dataset.dlg === 'close') {
    try {
      await api('/api/queries/' + encodeURIComponent(t.dataset.target) + '/close', {method: 'POST', body: {note: document.getElementById('cnote').value}});
      closeDialog(); toast('Query 已关闭'); render(true);
    } catch (err) { toast('关闭失败：' + err.message); }
    return;
  }
  if (t.id === 'probe') {
    const out = document.getElementById('probe-out');
    t.disabled = true; out.textContent = '测试中…';
    try {
      const r = await api('/api/settings/probe', {method: 'POST'});
      out.textContent = Object.entries(r).map(([k, v]) => ({extract: '抽取', review: '核验', fallback: '备用'}[k] || k) + ' ' +
        (v.ok ? '✓ ' + v.ms + ' ms' : '✕ ' + (v.code || '') + (v.detail ? '（' + v.detail + '）' : ''))).join(' · ');
    } catch (err) { out.textContent = '测试失败：' + err.message; }
    t.disabled = false;
  }
});

async function boot() {
  try {
    const [me, us] = await Promise.all([api('/api/me'), api('/api/users').catch(() => ({users: []}))]);
    S.me = me; S.users = us.users.length ? us.users : [me.user];
  } catch (e) {
    $view.innerHTML = '<p class="err">无法连接服务：' + esc(e.message) + '</p>'; return;
  }
  parse();
  renderHeader();
  render(false);
}
boot();
