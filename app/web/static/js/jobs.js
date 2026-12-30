import { IC, S, api, esc, render, toast } from './core.js';

/* ---------- AI 任务进度 ---------- */
const $job = document.getElementById('jobpanel');
const JOB_ICON = {waiting: '<span class="dot w"></span>', running: '<span class="dot r"></span>', done: IC.ok, failed: IC.missing};
async function startDraft(code) {
  let r;
  try { r = await api('/api/queries/' + encodeURIComponent(code) + '/draft', {method: 'POST'}); }
  catch (err) { toast('无法开始：' + err.message); return; }
  if (r.proposal_id) { toast('这条 Query 已有进行中的提案'); location.hash = '#proposal/' + r.proposal_id; return; }
  watchJob(r.job, {running: 'AI 正在草拟 ' + code + ' 的回复', done: '草稿已生成', failed: '没有生成草稿',
    note: '模型在只读资料上工作；结果要经过引用、数字、日期和原句核对，并由你确认后才会写入 EDC。',
    onDone: job => {
      if (job.result.proposal_id) { toast('草稿已生成，已进入你的待办'); location.hash = '#proposal/' + job.result.proposal_id; }
      else if (S.view === 'todo' || S.view === 'study') render(true);
    }});
}
function renderJob(job, o, elapsed) {
  const link = job.status === 'done' ? (o.link ? o.link(job) : job.result && job.result.proposal_id ? ['#proposal/' + job.result.proposal_id, '去审阅'] : null) : null;
  $job.innerHTML = '<div class="job-h"><b>' + esc(o[job.status] || job.status) + '</b><span class="mono muted">' + elapsed + ' s</span></div><ol class="job-steps">' +
    job.steps.map(st => '<li class="' + st.status + '">' + (JOB_ICON[st.status] || '') + '<span>' + esc(st.label) + '</span></li>').join('') + '</ol>' +
    (job.status === 'failed' ? '<p class="err" style="margin:8px 0 0">' + esc(job.error) + '</p>' : '') +
    (job.status === 'running' && o.note ? '<p class="muted" style="margin:8px 0 0;font-size:12px">' + esc(o.note) + '</p>' : '') +
    (job.status !== 'running' ? '<div class="job-f">' + (link ? '<a class="btn btn-primary btn-sm" href="' + esc(link[0]) + '" data-jobclose="1">' + esc(link[1]) + '</a>' : '') +
      '<button type="button" class="btn btn-sm" data-jobclose="1">关闭</button></div>' : '');
  $job.hidden = false;
}
function watchJob(id, o) {
  const t0 = Date.now();
  const tick = async () => {
    let job;
    try { job = await api('/api/jobs/' + id); }
    catch (err) { $job.innerHTML = '<p class="err">' + esc(err.message) + '</p><div class="job-f"><button type="button" class="btn btn-sm" data-jobclose="1">关闭</button></div>'; $job.hidden = false; return; }
    renderJob(job, o, Math.round((Date.now() - t0) / 1000));
    if (job.status === 'running') { setTimeout(tick, 1200); return; }
    if (job.status === 'done' && o.onDone) o.onDone(job);
    else if (S.view === 'todo' || S.view === 'study') render(true);
  };
  tick();
}

export { $job, startDraft, watchJob };
