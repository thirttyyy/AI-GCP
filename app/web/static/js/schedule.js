import { IC, S, api, esc, hm, md, render, toast } from './core.js';
import { watchJob } from './jobs.js';

function scheduleTable(rows) {
  return '<div class="tbl-box"><table class="tbl"><thead><tr><th>访视</th><th>说明</th><th>方案日</th><th>时间窗</th></tr></thead><tbody>' +
    rows.map(v => '<tr><td class="nw">' + esc(v.name) + '</td><td>' + esc(v.label) + '</td><td class="nw mono">D' + v.day + '</td><td class="nw mono">' +
      (v.before || v.after ? '−' + v.before + ' / +' + v.after + ' 天' : '当日') + '</td></tr>').join('') + '</tbody></table></div>';
}
function scheduleCard(sv, code) {
  if (!sv || !sv.self_built) return '';
  const has = sv.schedule.length;
  if (has && !sv.can_confirm) {
    const c = sv.confirmed;
    return '<section class="card flush"><div class="card-h" style="padding:16px 20px 0"><h2>访视计划</h2><span class="side">' +
      (c ? esc(c.by) + ' · ' + md(c.on) + ' 确认' + (c.from_ai ? (c.edited ? ' · 在 AI 草稿上修改后确认' : ' · 采用 AI 草稿') : ' · 人工填写') : '') +
      '</span></div>' + scheduleTable(sv.schedule) + '</section>';
  }
  if (!sv.can_confirm && !has && !sv.draft) return '';
  const d = sv.draft;
  const base = has ? sv.schedule : (d && d.preview && d.preview.length ? d.preview : []);
  S.sched = {code, rows: base.map(r => ({label: r.label, day: r.day, before: r.before, after: r.after}))};
  return '<section class="card" id="sched-card">' + scheduleEditor() + '</section>';
}
function scheduleEditor() {
  const sv = S.schedView || {}, d = sv.draft, has = (sv.schedule || []).length, edit = sv.can_confirm;
  const inp = (i, k, v, cls) => edit ? '<input type="text" class="' + (cls || '') + '" data-sch="' + i + '" data-k="' + k + '" value="' + esc(v) + '" aria-label="' + k + '"' + (cls ? ' inputmode="numeric"' : '') + '>' : esc(v);
  return '<div class="card-h"><h2>访视计划' + (has ? (sv.confirmed ? ' <span class="pill pill-ok">已确认</span>' : '') : ' <span class="pill pill-warn">待确认</span>') + '</h2><span class="side">' +
      (d ? 'AI 草稿 · ' + hm(d.at) + ' · 依据 <button type="button" class="ref" data-ref="' + esc(d.doc_ref) + '">[' + esc(d.doc_ref) + ']</button>' : '没有 AI 草稿，可以手工填写') + '</span></div>' +
    (d && d.error ? '<div class="notice warn" style="margin-bottom:10px">' + IC.warn + '<span>' + esc(d.error) + '</span></div>' : '') +
    '<p class="muted" style="margin:0 0 10px;font-size:12px">方案日以首次给药日为 D1，时间窗是允许提前 / 延后的天数。AI 从方案「访视安排」整理草稿：每行原句已逐字核对，周期性访视展开到 24 周，同一天的访视已合并。' +
      '确认后登记受试者时按此生成访视；登记受试者后不能再改（正式系统里走方案修正流程）。</p>' +
    '<div class="tbl-box"><table class="tbl sched"><thead><tr><th>#</th><th>访视说明</th><th>方案日 D</th><th>提前（天）</th><th>延后（天）</th>' + (edit ? '<th></th>' : '') + '</tr></thead><tbody>' +
      S.sched.rows.map((r, i) => '<tr><td class="mono muted">' + (i + 1) + '</td><td>' + inp(i, 'label', r.label) + '</td><td>' + inp(i, 'day', r.day, 'num-in') + '</td><td>' + inp(i, 'before', r.before, 'num-in') +
        '</td><td>' + inp(i, 'after', r.after, 'num-in') + '</td>' + (edit ? '<td><button type="button" class="btn-link" data-schdel="' + i + '">删除</button></td>' : '') + '</tr>').join('') +
      (S.sched.rows.length ? '' : '<tr><td colspan="6" class="muted">还没有访视。点「添加访视」手工填写，或让 AI 从方案整理。</td></tr>') + '</tbody></table></div>' +
    '<div class="pact" style="margin-top:10px">' + (edit ? '<button type="button" class="btn btn-sm" data-schadd="1">添加访视</button>' : '') +
      (sv.can_extract ? '<button type="button" class="btn btn-sm" data-schext="1">' + (d ? 'AI 重新整理' : '让 AI 从方案整理') + '</button>' : '') +
      (edit ? '<button type="button" class="btn btn-primary btn-sm" data-schok="1">确认访视计划</button>' : '<span class="muted" style="font-size:12px">确认访视计划需要 CRC、PI、机构办或 DM 角色，研究受理之后可以确认。</span>') + '</div>' +
    (d && d.rows && d.rows.length ? '<details class="srcrows"><summary>AI 依据的方案原文（' + d.rows.length + ' 行，原句已逐字核对）</summary><ul class="eth">' +
      d.rows.map(r => '<li><span class="pill ' + (r.numbers_ok ? 'pill-ok' : 'pill-warn') + '">' + (r.numbers_ok ? '数字可在原句找到' : '请核对数字') + '</span><div style="flex:1;min-width:0"><b>' + esc(r.label) + '</b> <span class="mono muted" style="font-size:12px">D' + r.day +
        (r.every ? ' · 每 ' + r.every + ' 天重复' : '') + ' · ' + (r.before || r.after ? '−' + r.before + ' / +' + r.after + ' 天' : '当日') + '</span>' + (r.note ? '<span class="sub">' + esc(r.note) + '</span>' : '') +
        '<blockquote>' + esc(r.quote) + '</blockquote></div></li>').join('') + '</ul>' +
      ((d.notes || []).length ? '<p class="muted" style="font-size:12px;margin:6px 0 0">' + d.notes.map(esc).join('；') + '</p>' : '') +
      ((d.problems || []).length ? '<p class="err" style="font-size:12px;margin:6px 0 0">未采信：' + d.problems.map(esc).join('；') + '</p>' : '') + '</details>' : '');
}
function renderSched() { const box = document.getElementById('sched-card'); if (box) box.innerHTML = scheduleEditor(); }
async function confirmSchedule(btn) {
  const rows = S.sched.rows.map(r => ({label: String(r.label).trim(), day: r.day, before: r.before || 0, after: r.after || 0}));
  if (!rows.length) { toast('访视计划为空'); return; }
  if (!confirm('确认后，登记受试者时将按这 ' + rows.length + ' 个访视生成访视；登记受试者后不能再修改。确认吗？')) return;
  btn.disabled = true;
  try { await api('/api/studies/' + encodeURIComponent(S.sched.code) + '/schedule', {method: 'POST', body: {items: rows}}); toast('访视计划已确认，已写入稽查轨迹'); render(true); }
  catch (err) { btn.disabled = false; toast('确认失败：' + err.message); }
}
async function extractSchedule(btn) {
  btn.disabled = true;
  let r;
  try { r = await api('/api/studies/' + encodeURIComponent(S.sched.code) + '/schedule/extract', {method: 'POST'}); }
  catch (err) { btn.disabled = false; toast('无法开始：' + err.message); return; }
  watchJob(r.job, {running: 'AI 正在从方案整理访视计划', done: '访视计划草稿已更新', failed: '没有整理出访视计划',
    note: '模型只整理草稿；每行原句逐字核对，核不上的不采信。由研究团队核对确认后才生效。',
    onDone: job => { toast(job.result.error || ('整理出 ' + job.result.visits + ' 个访视，请核对后确认')); render(true); }});
}

export { confirmSchedule, extractSchedule, renderSched, scheduleCard };
