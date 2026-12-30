import { $view, IC, S, actor, api, esc, hm, linkRefs, toast } from './core.js';

/* ---------- 质控与稽查 ---------- */
async function vAudit() {
  const code = document.getElementById('study-sel').value;
  const d = await api('/api/audit' + (code ? '?study=' + encodeURIComponent(code) : ''));
  $view.innerHTML = '<div class="pagehead"><div><h1>质控与稽查</h1><p>日常操作只能追加记录。演示数据重置会清空轨迹。</p></div></div>' +
    askCard(code) +
    '<section class="card flush"><div class="card-h" style="padding:16px 20px 0"><h2>稽查轨迹' + (code ? ' · ' + esc(code) : '') + '</h2><span class="side">' + d.events.length + ' 条 · 右上角可按研究筛选</span></div>' +
    (d.events.length ? '<div class="tbl-box"><table class="tbl"><thead><tr><th>编号</th><th>时间</th><th>操作者</th><th>动作</th><th>对象</th><th>研究</th><th>说明</th></tr></thead><tbody>' +
      d.events.map(e => '<tr data-evref="AUD#' + e.id + '"><td class="nw mono muted" style="font-size:11px">AUD#' + e.id + '</td><td class="nw mono">' + hm(e.ts) + '</td><td class="nw">' + actor(e) + '</td><td>' + esc(e.action) + '</td>' +
        '<td class="nw mono" style="font-size:12px">' + esc(e.target_type) + (e.target_id ? ' · ' + esc(e.target_id) : '') + '</td>' +
        '<td class="nw">' + (e.study ? '<span class="code">' + esc(e.study) + '</span>' : '<span class="muted">—</span>') + '</td>' +
        '<td class="ink2">' + esc(e.reason) + '</td></tr>').join('') + '</tbody></table></div>'
      : '<p class="muted" style="padding:0 20px 20px">没有稽查事件。</p>') + '</section>';
  if (S.askLast && S.askLast.code === code) document.getElementById('askout').innerHTML = S.askLast.html;
}

/* ---------- 稽查问答 ---------- */
function askCard(code) {
  const ex = code === 'GCP-2026-001' || !code
    ? ['SAE-001 的报告是谁签署的？', '受试者 S007 最近有哪些质控发现和 Query？', '哪些 AI 提案被拒绝了，原因是什么？', '今天谁切换过演示身份？']
    : ['这个研究的立项申请是谁受理的？', '访视计划是谁确认的，有没有改过 AI 草稿？', '哪些数据是手工录入的？', 'AI 预审发现了哪些问题？'];
  return '<section class="card ask"><div class="card-h"><h2>稽查问答</h2><span class="side">' + (S.me.model_configured ? '点击事件编号查看依据，提问会留痕' : '未接入模型，仅检索可见事件，提问会留痕') + '</span></div>' +
    '<form id="askform" class="askrow"><label class="sr" for="askq">问题</label><input type="text" id="askq" maxlength="200" placeholder="用自然语言问，例如：' + esc(ex[0]) + '" autocomplete="off">' +
      '<button type="submit" class="btn btn-primary">提问</button></form>' +
    '<div class="chips" style="margin-top:8px">' + ex.map(q => '<button type="button" class="chip-btn" data-askq="' + esc(q) + '">' + esc(q) + '</button>').join('') + '</div>' +
    '<div id="askout" aria-live="polite"></div></section>';
}
async function runAsk(q) {
  const code = document.getElementById('study-sel').value;
  const out = document.getElementById('askout');
  if (!q.trim()) { toast('请输入问题'); return; }
  out.innerHTML = '<div class="answer"><p class="muted">检索稽查轨迹…</p></div>';
  let r;
  try { r = await fetch('/api/ask?q=' + encodeURIComponent(q) + (code ? '&study=' + encodeURIComponent(code) : ''), {credentials: 'same-origin'}); }
  catch (err) { out.innerHTML = '<p class="err">请求失败：' + esc(err.message) + '</p>'; return; }
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch (e) { /* not JSON */ } out.innerHTML = '<p class="err">' + esc(m) + '</p>'; return; }
  let text = '', meta = null, done = null, error = '';
  const paint = () => {
    out.innerHTML = '<div class="answer"><p class="q">问：' + esc(q) + '</p>' +
      (error ? '<div class="notice warn">' + IC.warn + '<span>' + esc(error) + '</span></div>' : '') +
      (text ? '<p class="a">' + linkRefs(text) + (done ? '' : '<span class="caret"></span>') + '</p>' : (error ? '' : '<p class="muted">生成回答中…</p>')) +
      (done && done.problems.length ? '<div class="notice warn">' + IC.warn + '<span>守卫提示：' + esc(done.problems.join('；')) + '（这些内容未能在轨迹中核实，请以事件原文为准）</span></div>' : '') +
      (done ? '<p class="muted" style="font-size:12px;margin:6px 0 0">模型 ' + esc(done.model || '—') + ' · 引用 ' + done.cited.length + ' 条事件 · 本次问答已写入稽查轨迹</p>' : '') +
      (meta ? '<details class="srcrows"' + (error ? ' open' : '') + '><summary>依据：检索到 ' + meta.events.length + ' 条相关事件（' + esc(meta.scope) + '）</summary><ul class="rows dense">' +
        meta.events.map(e => '<li data-evref="' + esc(e.ref) + '"><span class="mono muted" style="font-size:11px">' + esc(e.ref) + '</span><span class="ts">' + hm(e.ts) + '</span>' + actor({actor_type: e.actor_type, actor_name: e.actor}) +
          '<div style="flex:1;min-width:0">' + esc(e.action) + (e.target ? ' <span class="muted mono" style="font-size:11px">' + esc(e.target) + '</span>' : '') + (e.reason ? '<span class="sub">' + esc(e.reason) + '</span>' : '') + '</div></li>').join('') + '</ul></details>' : '') + '</div>';
  };
  const reader = r.body.getReader(), dec = new TextDecoder();
  let buf = '';
  for (;;) {
    const {value, done: end} = await reader.read();
    if (end) break;
    buf += dec.decode(value, {stream: true});
    let i;
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
      const ev = (chunk.match(/^event: (.*)$/m) || [])[1], raw = (chunk.match(/^data: (.*)$/m) || [])[1];
      if (!ev || raw == null) continue;
      const data = JSON.parse(raw);
      if (ev === 'meta') meta = data; else if (ev === 'delta') text += data.text; else if (ev === 'done') done = data; else if (ev === 'error') error = data.message;
      paint();
    }
  }
  if (!done && !error) { done = {problems: [], cited: [], model: ''}; paint(); }
  S.askLast = {code, html: out.innerHTML};
}

export { runAsk, vAudit };
