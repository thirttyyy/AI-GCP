import {
  $view, IC, S, actor, api, closeDialog, conf, diffHtml, emptyCard, esc, exportText, hm,
  linkRefs, md, openDialog, pstatus, render, renderHeader, tier, toast,
} from './core.js';
import { saeAcceptDialog, saeCard } from './safety.js';
import { prereviewCard } from './startup.js';

/* ---------- 提案中心 ---------- */
const SCOPES = [['open', '进行中'], ['mine', '待我处理'], ['done', '已结束'], ['all', '全部']];
async function vProposals() {
  const d = await api('/api/proposals?scope=' + encodeURIComponent(S.scope));
  $view.innerHTML = '<div class="pagehead"><div><h1>提案中心</h1><p>提案由相应角色逐步审批。最后一人确认后，系统才会写入演示库并回读核验。</p></div></div>' +
    '<div class="seg" role="group" aria-label="范围">' + SCOPES.map(([k, l]) => '<button type="button" data-scope="' + k + '" aria-pressed="' + (k === S.scope) + '">' + l + '</button>').join('') + '</div>' +
    (d.proposals.length ? '<section class="card flush"><div class="tbl-box"><table class="tbl"><thead><tr><th>编号</th><th>提案</th><th>研究</th><th>档位</th><th>状态</th><th>当前环节</th><th>置信度</th><th>创建</th></tr></thead><tbody>' +
      d.proposals.map(p => '<tr><td class="nw"><a class="code" href="#proposal/' + p.id + '">' + esc(p.code) + '</a></td>' +
        '<td class="title-cell"><a href="#proposal/' + p.id + '">' + esc(p.title) + '</a><span class="sub">' + esc(p.action_label) + ' · ' + esc(p.lifecycle) + '</span></td>' +
        '<td class="nw code">' + esc(p.study) + '</td><td class="nw">' + tier(p.tier, p.tier_label) + '</td>' +
        '<td class="nw">' + pstatus(p.status) + (p.escalated_to ? '<span class="sub">已升级给 ' + esc(p.escalated_to) + '</span>' : '') + '</td>' +
        '<td>' + (p.current_stage ? esc(p.current_stage.label) + '<span class="sub">' + esc(p.current_stage.role_labels.join(' / ')) +
          (p.can_act ? ' · 轮到你' : '') + '</span>' : '<span class="muted">—</span>') + '</td>' +
        '<td class="nw">' + conf(p.confidence) + '</td><td class="nw mono">' + hm(p.created_at) + '</td></tr>').join('') +
      '</tbody></table></div></section>'
      : emptyCard('没有符合条件的提案', S.scope === 'mine' ? '当前没有轮到你处理的提案。' : '切换范围或身份看看；CRC 可以在待办里让 AI 草拟 Query 回复。'));
}

const STAGE_STATE = {done: ['st-ok', '已完成'], current: ['st-accent', '进行中'], waiting: ['st-muted', '等待'], stopped: ['st-danger', '已终止']};
async function vProposal() {
  let p;
  try { p = await api('/api/proposals/' + encodeURIComponent(S.pid)); }
  catch (e) {
    if (e.status === 404) {
      $view.innerHTML = emptyCard('没有这个提案，或当前身份无权查看', '提案随研究授权可见。', '<a class="btn" href="#proposals">返回提案中心</a>');
      return;
    }
    throw e;
  }
  S.proposal = p;
  const edited = p.human_text && p.human_text !== p.ai_text;
  const isStudy = p.action_key === 'study.create', x = p.extra || {};
  const blocked = isStudy && (x.blockers || []).length && p.can_act;
  const isQc = p.action_key === 'query.send';
  const isSae = p.action_key === 'sae.report';
  S.pendingFields = null;
  const draftTitle = isStudy ? '形式审查意见（受理通知）' : isQc ? 'Query 草稿（发给研究中心）' : 'Query 回复草稿';
  const signing = isQc && p.current_stage && p.current_stage.kind === 'sign';
  let draftCard;
  if (isSae) {
    draftCard = saeCard(p, x);
  } else if (p.can_act) {
    draftCard = '<section class="card"><div class="card-h"><h2>' + draftTitle + '</h2><span class="side">可直接修改；修改会单独留痕</span></div>' +
      (blocked ? '<div class="notice danger" style="margin-bottom:12px">' + IC.missing + '<span>存在阻断项：' + esc(x.blockers.join('；')) + '。不能受理，只能拒绝并写明需补正的内容（申请将被退回）。</span></div>' : '') +
      '<label class="sr" for="ptext">' + draftTitle + '</label><textarea id="ptext" class="ptext" rows="' + (isStudy ? 8 : 5) + '">' + esc(p.current_text) + '</textarea>' +
      '<div class="diffbox" id="pdiff"' + (edited ? '' : ' hidden') + '><span class="label-h">与原稿的差异</span><p id="pdiff-body">' + (edited ? diffHtml(p.ai_text, p.current_text) : '') + '</p></div>' +
      (isStudy ? (blocked ? '<div class="export"><span class="label-h">拒绝后</span><p>申请 ' + esc(x.application_no || '') + ' 状态改为「已退回」，拒绝原因记入申请并通知研究团队</p></div>'
          : '<div class="export"><span class="label-h">批准后系统将执行</span><p>在 CTMS 创建研究 <b class="mono">' + esc(x.proposed_code || '') + '</b>（申请 ' + esc(x.application_no || '') +
          '），状态改为「立项中」，并把上面的意见作为受理通知记入研究</p></div>')
        : '<div class="export"><span class="label-h">' + (isQc ? '将在模拟 EDC 发出的 Query' : '将写入 EDC 的文本') + '（内部编号换成源文件名称）</span><p id="pexport">' + esc(p.export_preview) + '</p></div>') +
      '<div class="pact"><button type="button" class="btn btn-sign" data-pact="accept"' + (blocked ? ' disabled' : '') + '>' + (isStudy ? '受理并签名' : signing ? '签发并写入 EDC' : '确认并提交') + '</button>' +
        '<button type="button" class="btn" data-pact="restore">恢复原稿</button>' +
        '<button type="button" class="btn btn-danger-text" data-pact="reject">拒绝</button></div></section>';
  } else {
    const text = p.final ? p.final.text : p.current_text;
    draftCard = '<section class="card"><div class="card-h"><h2>' + (p.final ? '最终版' : draftTitle) + '</h2><span class="side">' +
        (p.final ? '已由 ' + esc(p.final.approved_by) + ' 确认' : (p.current_stage ? '等待 ' + esc(p.current_stage.role_labels.join(' / ')) + ' 处理' : esc(p.status))) + '</span></div>' +
      '<p class="ptext-ro">' + linkRefs(text) + '</p>' +
      (edited ? '<div class="diffbox"><span class="label-h">人工修改（' + esc(p.human_by) + '）与原稿的差异</span><p>' + diffHtml(p.ai_text, p.human_text) + '</p></div>' : '') +
      (isStudy ? (p.final && p.final.study_code ? '<div class="export"><span class="label-h">已写入 CTMS</span><p>研究 <a class="mono" href="#study/' + esc(p.final.study_code) + '">' + esc(p.final.study_code) + '</a> 已创建，状态「' + esc(x.study_stage || '') + '」</p></div>' : '')
        : p.final ? '<div class="export"><span class="label-h">' + (isQc && p.final.query_code ? '已在模拟 EDC 发出 <a class="mono" href="#study/' + esc(p.study) + '/queries">' + esc(p.final.query_code) + '</a>' : '已写入 EDC 的文本') + '</span><p>' + esc(p.final.export_text) + '</p></div>'
        : '<div class="export"><span class="label-h">将写入 EDC 的文本</span><p>' + esc(p.export_preview) + '</p></div>') +
      (p.can_route ? '<div class="pact"><button type="button" class="btn btn-primary" data-pact="route">提交审批</button></div>' : '') + '</section>';
  }
  const quotes = (p.quotes || []).map(q => '<li class="quote ' + (q.verified ? 'ok' : 'bad') + '">' + (q.verified ? IC.ok : IC.missing) +
    '<div><span class="mono" style="font-size:12px">' + esc(q.source || '未注明来源') + '</span> · <span class="' + (q.verified ? 'st-ok' : 'st-danger') + '">' + esc(q.label) + '</span>' +
    '<blockquote>' + esc(q.text) + '</blockquote></div></li>').join('');
  const a = x.application || {};
  const appCard = isStudy ? '<section class="card"><div class="card-h"><h2>立项申请</h2><span class="side">' + esc(a.applied_by || '') + ' · ' + md(a.applied_on) + ' 提交</span></div>' +
      '<dl class="dl"><dt>研究名称</dt><dd>' + esc(a.title) + '</dd><dt>申办方</dt><dd>' + esc(a.sponsor) + '</dd><dt>方案编号</dt><dd class="mono">' + esc(a.sponsor_protocol_no) + '</dd>' +
      '<dt>期别 / 科室</dt><dd>' + esc(a.phase) + ' · ' + esc(a.department) + '</dd><dt>主要研究者</dt><dd>' + esc(a.pi_name) + '</dd><dt>目标例数</dt><dd class="num">' + esc(a.target) + '</dd>' +
      '<dt>方案版本</dt><dd class="mono">' + esc(a.protocol_version) + '</dd><dt>人类遗传资源</dt><dd>' + (a.hgr_required ? '涉及' : '不涉及') + '</dd></dl></section>' : '';
  const ruleOnly = isQc && p.model === '本地规则';
  const main = draftCard + appCard + (isStudy && x.prereview ? prereviewCard(x.prereview, {}) : '') +
    (ruleOnly ? '' : '<section class="card"><div class="card-h"><h2>AI 说明</h2><span class="side">模型 ' + esc(p.model || '—') + '</span></div>' +
      '<p class="lead">' + (p.explanation ? linkRefs(p.explanation) : '<span class="muted">说明未通过核对，已隐藏；请以证据为准。</span>') + '</p>' +
      (p.suggested_action ? '<p class="muted" style="margin:8px 0 0">建议动作：' + esc(p.suggested_action) + '</p>' : '') +
      (p.problem_list.length ? '<div class="notice warn" style="margin-top:12px">' + IC.warn + '<div><b>守卫提示</b><br>' + p.problem_list.map(esc).join('<br>') + '</div></div>' : '') +
    '</section>') +
    (isStudy || ruleOnly ? '' : '<section class="card"><div class="card-h"><h2>' + (isSae ? '核对' : '三段核验') + '</h2><span class="side">' + (isSae ? '事实由代码预填，叙述由模型起草并核对' : '证据、反证与处置建议') + '</span></div>' +
      (p.checks.length ? '<ul class="checks">' + p.checks.map(c => '<li><b>' + esc(c.label) + '</b><p>' + linkRefs(c.text) + '</p></li>').join('') + '</ul>'
        : '<p class="muted" style="margin:0">本次模型解释未完成，发现由规则成立，Query 草稿按规则模板生成。</p>') + '</section>') +
    (quotes && !isStudy ? '<section class="card"><div class="card-h"><h2>原句核对</h2><span class="side">原句必须逐字出现在源记录中</span></div><ul class="quotes">' + quotes + '</ul></section>' : '') +
    '<section class="card"><div class="card-h"><h2>证据（源记录）</h2><span class="side">' + p.evidence.length + ' 条 · 只读</span></div><ul class="evidence">' +
      p.evidence.map(e => '<li data-evref="' + esc(e.ref) + '">' + (e.ref.startsWith('D#') ? '<button type="button" class="ref ref-tag" data-ref="' + esc(e.ref) + '">[' + esc(e.ref) + ']</button>' : '<span class="ref-tag">[' + esc(e.ref) + ']</span>') +
        '<div><b>' + esc(e.label) + '</b><p>' + esc(e.text) + '</p></div></li>').join('') +
    '</ul></section>';
  const side =
    '<section class="card"><div class="card-h"><h2>审批链</h2><span class="side">由动作类型固定，不由模型决定</span></div><ol class="stages">' +
      p.stages.map(st => { const [cls, txt] = STAGE_STATE[st.state] || ['st-muted', st.state];
        return '<li class="' + esc(st.state) + '"><span class="st ' + cls + '">' + txt + '</span><b>' + esc(st.label) + '</b><span class="muted">' + esc(st.role_labels.join(' / ')) + '</span>' +
          (st.meaning ? '<span class="meaning">签名含义：' + esc(st.meaning) + '</span>' : '') + '</li>'; }).join('') +
      '<li class="after"><span class="st st-muted">之后</span><span class="muted">' + esc(p.after) + '</span></li></ol></section>' +
    '<section class="card"><div class="card-h"><h2>本提案的稽查轨迹</h2><span class="side">' + p.history.length + ' 条</span></div><ul class="rows">' +
      p.history.map(e => '<li><span class="ts">' + hm(e.ts) + '</span>' + actor(e) + '<div style="flex:1;min-width:0">' + esc(e.action) +
        (e.signature ? '<div class="sig">电子签名 · ' + esc(e.signature.signer) + ' · 内容哈希 <span class="mono">' + esc(String(e.signature.content_hash).slice(0, 12)) + '…</span></div>' : '') +
        (e.reason ? '<div class="muted" style="font-size:12px">' + esc(e.reason) + '</div>' : '') + '</div></li>').join('') + '</ul></section>';
  $view.innerHTML = '<nav class="crumbs" aria-label="位置"><a href="#proposals">提案中心</a>' + IC.arrow + '<span class="code">' + esc(p.code) + '</span></nav>' +
    '<div class="pagehead"><div style="max-width:820px"><div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:6px">' +
      tier(p.tier, p.tier_label) + pstatus(p.status) + conf(p.confidence) +
      (p.due_at && p.current_stage ? '<span class="due">截止 ' + hm(p.due_at) + '</span>' : '') +
      (p.escalated_to ? '<span class="pill pill-warn">已升级给 ' + esc(p.escalated_to) + '</span>' : '') + '</div>' +
      '<h1 style="font-size:20px">' + esc(p.title) + '</h1>' +
      '<p>' + esc(p.action_label) + ' · ' + esc(p.lifecycle) + ' · <a href="#study/' + esc(p.study) + (isStudy ? '' : isSae ? '/safety' : isQc ? '/visits' + (x.visit_id ? '/' + x.visit_id : '') : '/queries') + '">' + esc(p.study) + '</a>' + (p.subject ? ' · ' + esc(p.subject) : '') +
        (isQc && x.finding ? ' · 规则 <span class="mono">' + esc(x.finding.rule_id) + '</span>' : '') +
        ' · ' + esc(p.created_by) + ' 于 ' + hm(p.created_at) + ' 发起</p>' +
      '<p class="conclusion">结论：' + esc(p.conclusion) + '</p></div></div>' +
    '<div class="cols"><div class="col-main">' + main + '</div><aside class="col-side" aria-label="审批与留痕">' + side + '</aside></div>';
}

function acceptDialog() {
  const p = S.proposal, st = p.current_stage, text = document.getElementById('ptext').value.trim();
  if (p.action_key === 'sae.report') { saeAcceptDialog(p, st, text); return; }
  const isStudy = p.action_key === 'study.create';
  if (!text) { toast(isStudy ? '形式审查意见不能为空' : '回复正文不能为空'); return; }
  openDialog('<h2 id="dlg-title">' + (isStudy ? '受理立项' : '确认并提交') + '</h2>' +
    '<p class="muted">环节：' + esc(st.label) + ' · 你的身份：' + esc(S.me.user.name) + '（' + esc(S.me.user.role_name) + '）</p>' +
    '<div class="sigmeaning"><b>签名含义</b><br>' + esc(st.meaning) + '</div>' +
    (isStudy ? '<p>受理后在 CTMS 创建研究 <b class="mono">' + esc((p.extra || {}).proposed_code || '') + '</b>，状态「立项中」。</p><span class="label-h">受理通知（形式审查意见）</span><blockquote>' + esc(text) + '</blockquote>'
      : '<span class="label-h">' + (p.action_key === 'query.send' ? (st.kind === 'sign' ? '将在模拟 EDC 发出的 Query' : '提交 DM / CRA 签发的 Query') : '将写入 EDC 的回复') + '</span><blockquote>' + esc(exportText(text, p.ref_labels || {})) + '</blockquote>') +
    (text !== p.ai_text ? '<p class="muted" style="font-size:12px">你修改了原稿，修改会作为独立的稽查事件保存。</p>' : '') +
    '<label class="ack"><input type="checkbox" id="ack"> 我已阅读并确认以上签名含义</label>' +
    '<div class="dlg-f"><button type="button" class="btn" data-dlg="cancel">取消</button>' +
    '<button type="button" class="btn btn-sign" data-dlg="accept" disabled>以电子签名确认</button></div>');
}
function rejectDialog() {
  openDialog('<h2 id="dlg-title">拒绝提案</h2><p class="muted">拒绝原因会写入稽查轨迹；同类提案被连续拒绝时，后续会自动降级为仅提示。</p>' +
    '<label class="label-h" for="reason">拒绝原因（必填）</label><textarea id="reason" rows="3" maxlength="500"></textarea>' +
    '<div class="dlg-f"><button type="button" class="btn" data-dlg="cancel">取消</button><button type="button" class="btn btn-danger-text" data-dlg="reject">确认拒绝</button></div>');
}
function closeQueryDialog(code) {
  openDialog('<h2 id="dlg-title">关闭 Query ' + esc(code) + '</h2><p class="muted">关闭是人工动作：请先核对研究中心的回复与源文件一致。AI 不参与关闭。</p>' +
    '<label class="label-h" for="cnote">关闭说明（可选）</label><input type="text" id="cnote" maxlength="200" placeholder="例如：回复与源文件一致">' +
    '<div class="dlg-f"><button type="button" class="btn" data-dlg="cancel">取消</button><button type="button" class="btn btn-primary" data-dlg="close" data-target="' + esc(code) + '">确认关闭</button></div>');
}
async function proposalAct(body, okMsg) {
  try {
    const p = await api('/api/proposals/' + S.pid + '/act', {method: 'POST', body});
    closeDialog();
    toast(okMsg(p));
    if (p.action_key === 'study.create') { S.me = await api('/api/me'); renderHeader(); }
    render(true);
  } catch (err) { toast('操作失败：' + err.message); }
}

export { acceptDialog, closeQueryDialog, proposalAct, rejectDialog, vProposal, vProposals };
