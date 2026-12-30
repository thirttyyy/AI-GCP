import {
  $dlg, F, S, api, closeDialog, entryNote, esc, fv, md, openDialog, opts, render, toast,
  ymd,
} from './core.js';
import { openVisit } from './visits.js';

function entryDialog(kind, preset) {
  const e = S.entry || {}, v = preset && preset.fromSafety ? null : S.curVisit, today = S.me.today;
  const foot = (label) => '<div class="dlg-f"><button type="button" class="btn" data-dlg="' + (v && kind !== 'subject' && !(preset && preset.fromSafety) ? 'backvisit' : 'cancel') + '">返回</button>' +
    '<button type="button" class="btn btn-primary" data-entsave="' + kind + '">' + label + '</button></div>';
  const who = v && kind !== 'subject' ? '<p class="muted">' + esc(v.subject) + (['visit', 'lab'].includes(kind) ? ' · ' + esc(v.name) + ' · 计划 ' + ymd(v.planned_on) + '（窗口 ' + md(v.window[0]) + ' ~ ' + md(v.window[1]) + '）' : '') + '</p>' : '';
  const subjSel = preset && preset.fromSafety ? F('受试者', '<select id="e-subj">' + (S.safety.subjects || []).map(x => '<option value="' + x.id + '">' + esc(x.code) + '</option>').join('') + '</select>') : '';
  let title, body, label = '保存';
  if (kind === 'subject') {
    title = '登记受试者'; label = '登记';
    body = '<div class="form-grid">' + F('受试者编号', '<input type="text" id="e-code" placeholder="留空自动编号，如 S001" maxlength="20">') +
      F('性别', '<select id="e-sex">' + opts(['男', '女'], '', '请选择') + '</select>') + F('年龄', '<input type="text" id="e-age" inputmode="numeric">') +
      F('知情同意日期', '<input type="date" id="e-cons" max="' + today + '">') + F('首次给药日（D1）', '<input type="date" id="e-day1">') +
      F('知情同意书版本', '<input type="text" id="e-icf" placeholder="留空用当前生效版本" maxlength="20">') + '</div>' +
      '<p class="muted" style="font-size:12px">登记后按已确认的访视计划、以 D1 为基准生成全部访视。</p>';
  } else if (kind === 'visit') {
    title = v.actual_on ? '修改访视记录' : '记录访视完成';
    const ecrf = v.ecrf || {}, vit = ecrf['生命体征'] || {};
    const checks = Object.entries(ecrf).filter(([k, x]) => x && typeof x === 'object' && !Array.isArray(x) && x.done_on);
    while (checks.length < 2) checks.push(['', {}]);
    body = '<div class="form-grid">' + F('访视实际日期', '<input type="date" id="e-actual" max="' + today + '" value="' + esc(v.actual_on || '') + '">') + '<span></span>' +
      F('体重（kg）', '<input type="text" id="e-wt" inputmode="decimal" value="' + esc(vit['体重'] ?? '') + '">') + F('收缩压 / 舒张压（mmHg）', '<span class="pair"><input type="text" id="e-sbp" inputmode="numeric" value="' + esc(vit['收缩压'] ?? '') + '"><input type="text" id="e-dbp" inputmode="numeric" value="' + esc(vit['舒张压'] ?? '') + '"></span>') + '</div>' +
      '<h3 class="label-h" style="margin:14px 0 6px">检查项目（如心电图、影像）：检查日期在窗口外时，质控规则 R-011 会提示</h3>' +
      checks.slice(0, 3).map(([k, x], i) => '<div class="form-grid three">' + F('项目', '<input type="text" data-chk="' + i + '" data-ck="name" value="' + esc(k) + '" placeholder="如 心电图">') +
        F('检查日期', '<input type="date" data-chk="' + i + '" data-ck="done_on" max="' + today + '" value="' + esc(x.done_on || '') + '">') + F('结果', '<input type="text" data-chk="' + i + '" data-ck="result" value="' + esc(x.result || '') + '">') + '</div>').join('');
  } else if (kind === 'lab') {
    title = '录入检验结果';
    body = '<div class="form-grid">' + F('检验项目', '<input type="text" id="e-item" placeholder="如 ALT" maxlength="20">') + F('结果', '<input type="text" id="e-val" inputmode="decimal">') +
      F('单位', '<input type="text" id="e-unit" placeholder="如 U/L" maxlength="20">') + F('采样日期', '<input type="date" id="e-coll" max="' + today + '" value="' + esc(v.actual_on || '') + '">') +
      F('参考下限', '<input type="text" id="e-lo" inputmode="decimal">') + F('参考上限', '<input type="text" id="e-hi" inputmode="decimal">') +
      (e.can_judge ? F('临床意义（研究者判定）', '<select id="e-cs">' + opts(e.cs_values || [], '', '暂不判定') + '</select>', true)
        : '<p class="muted full" style="font-size:12px;grid-column:1/-1;margin:0">临床意义由研究者（PI / Sub-I）判定；异常值没有判定时，质控规则 R-012 / R-013 会提示。</p>') + '</div>';
  } else if (kind === 'note') {
    title = '录入病程记录';
    body = '<div class="form-grid">' + F('记录日期', '<input type="date" id="e-wr" max="' + today + '" value="' + esc(today) + '">') + F('类型', '<select id="e-kind">' + opts(e.note_kinds || ['病程记录'], '病程记录') + '</select>') +
      F('正文', '<textarea id="e-text" rows="5" maxlength="3000" placeholder="照病历原文录入。AI 质控会从这里抽取可能的不良事件，并逐字核对原句。"></textarea>', true) + '</div>';
  } else if (kind === 'ae') {
    title = '记录不良事件';
    body = '<div class="form-grid">' + subjSel + F('事件名称', '<input type="text" id="e-term" maxlength="40" placeholder="如 肺炎">') + F('发生日期', '<input type="date" id="e-onset" max="' + today + '">') +
      F('转归', '<select id="e-out">' + opts(e.outcomes || [], '未恢复') + '</select>') +
      '<label class="fld chk"><input type="checkbox" id="e-serious"><span>严重不良事件（SAE）：获知后 24 小时内报告</span></label>' +
      F('严重性标准', '<select id="e-crit">' + opts(e.serious_criteria || [], '', '非 SAE 不填') + '</select>') + F('研究团队获知时间', '<input type="datetime-local" id="e-aware">') + '</div>' +
      '<p class="muted" style="font-size:12px">严重程度、与研究药物的关系、预期性不在这里填写：SAE 由主要研究者在报告签署环节判断，AI 不预填。</p>';
  } else if (kind === 'exposure') {
    title = '录入研究用药';
    body = '<div class="form-grid">' + F('药物', '<input type="text" id="e-drug" maxlength="60" placeholder="如 GT-417 注射液">') + F('周期 / 访视', '<input type="text" id="e-cycle" maxlength="20" placeholder="如 C1D1">') +
      F('剂量', '<input type="text" id="e-dose" maxlength="20">') + F('单位', '<input type="text" id="e-dunit" maxlength="20" placeholder="如 mg/kg">') +
      F('途径', '<input type="text" id="e-route" maxlength="20" placeholder="如 静脉输注">') + F('给药日期', '<input type="date" id="e-given" max="' + today + '" value="' + esc((v && v.actual_on) || '') + '">') +
      F('末次日期（连续给药时）', '<input type="date" id="e-end" max="' + today + '">') + '</div>';
  }
  openDialog('<h2 id="dlg-title">' + title + '</h2>' + who + entryNote(e) + body + foot(label));
}

async function entrySave(kind, btn) {
  const v = S.curVisit, code = S.study && S.study.code;
  let path, body;
  if (kind === 'subject') { path = '/api/studies/' + encodeURIComponent(code) + '/subjects'; body = {code: fv('e-code'), sex: fv('e-sex'), age: fv('e-age'), consented_on: fv('e-cons'), day1: fv('e-day1'), consent_version: fv('e-icf')}; }
  else if (kind === 'visit') {
    const checks = [];
    $dlg.querySelectorAll('[data-chk]').forEach(x => { const i = Number(x.dataset.chk); checks[i] = checks[i] || {}; checks[i][x.dataset.ck] = x.value.trim(); });
    path = '/api/visits/' + v.id + '/record'; body = {actual_on: fv('e-actual'), vitals: {'体重': fv('e-wt'), '收缩压': fv('e-sbp'), '舒张压': fv('e-dbp')}, checks: checks.filter(c => c && c.name)};
  } else if (kind === 'lab') { path = '/api/visits/' + v.id + '/labs'; body = {item: fv('e-item'), value: fv('e-val'), unit: fv('e-unit'), collected_on: fv('e-coll'), ref_low: fv('e-lo'), ref_high: fv('e-hi'), clinical_significance: fv('e-cs')}; }
  else {
    const sid = document.getElementById('e-subj') ? fv('e-subj') : v.subject_id;
    path = '/api/subjects/' + sid + '/' + {note: 'notes', ae: 'aes', exposure: 'exposures'}[kind];
    body = kind === 'note' ? {written_on: fv('e-wr'), kind: fv('e-kind'), text: fv('e-text')}
      : kind === 'ae' ? {term: fv('e-term'), onset_on: fv('e-onset'), outcome: fv('e-out'), serious: document.getElementById('e-serious').checked, serious_criteria: fv('e-crit'), aware_at: fv('e-aware')}
      : {drug: fv('e-drug'), cycle: fv('e-cycle'), dose: fv('e-dose'), unit: fv('e-dunit'), route: fv('e-route'), given_on: fv('e-given'), end_on: fv('e-end')};
  }
  btn.disabled = true;
  let r;
  try { r = await api(path, {method: 'POST', body}); }
  catch (err) { btn.disabled = false; toast('保存失败：' + err.message); return; }
  const msg = {subject: '已登记 ' + r.subject + '，生成 ' + r.visits + ' 个访视', visit: '访视已记录：' + r.status, lab: '检验已录入 ' + r.ref, note: '病程已录入 ' + r.ref,
    ae: '已记录 ' + r.code + (r.code.startsWith('SAE') ? '：请在「AE / SAE」页让 AI 草拟报告' : ''), exposure: '用药已录入 ' + r.ref}[kind];
  toast(msg + '（已留痕）');
  if (v && kind !== 'subject' && document.getElementById('e-subj') == null) { await render(true); openVisit(v.id); }
  else { closeDialog(); render(true); }
}

export { entryDialog, entrySave };
