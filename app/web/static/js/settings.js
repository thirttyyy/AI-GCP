import { $view, IC, api, esc, tier } from './core.js';

/* ---------- 设置 ---------- */
async function vSettings() {
  const d = await api('/api/settings');
  const ep = d.endpoint, m = d.matrix;
  let lastStage = '';
  const rows = m.actions.map(a => {
    let head = '';
    if (a.stage !== lastStage) { lastStage = a.stage; head = '<tr class="stage"><td colspan="' + (m.roles.length + 3) + '">' + esc(a.stage) + '</td></tr>'; }
    return head + '<tr><td>' + esc(a.label) + (a.note ? '<span class="sub">' + esc(a.note) + '</span>' : '') + '</td><td class="nw">' + tier(a.tier, a.tier_label) + '</td>' +
      '<td class="nw" style="font-size:12px">' + esc({auto: 'AI 自动', propose: 'AI 提议', never: '仅限人工'}[a.ai]) + '</td>' +
      m.roles.map(r => a.roles.includes(r.code) ? '<td class="c" aria-label="可执行">✓</td>' : '<td class="c none" aria-label="不可执行">·</td>').join('') + '</tr>';
  }).join('');
  $view.innerHTML = '<div class="pagehead"><div><h1>设置</h1><p>模型端点、权限模式与权限矩阵。修改端点与模式请编辑 .env 后重启。</p></div></div>' +
    '<div class="cols"><div class="col-main">' +
      '<section class="card flush"><div class="card-h" style="padding:16px 20px 0"><h2>权限矩阵</h2><span class="side">AI 服务账号不在任何一列里</span></div>' +
      '<div class="tbl-box"><table class="tbl matrix"><thead><tr><th>动作</th><th>档位</th><th>AI 参与</th>' +
      m.roles.map(r => '<th title="' + esc(r.name) + '">' + esc(r.label) + '</th>').join('') + '</tr></thead><tbody>' + rows + '</tbody></table></div></section>' +
    '</div><aside class="col-side" aria-label="端点与模式">' +
      '<section class="card"><div class="card-h"><h2>模型端点</h2><span class="side">' + (ep.configured ? '<span class="st st-ok">已配置模型</span>' : '<span class="st st-warn">本地规则模式</span>') + '</span></div>' +
        '<dl class="dl">' + (ep.label ? '<dt>说明</dt><dd>' + esc(ep.label) + '</dd>' : '') +
        '<dt>抽取模型</dt><dd class="mono">' + esc(ep.extract_model || '—') + '</dd><dt>核验模型</dt><dd class="mono">' + esc(ep.review_model || '—') + '</dd>' +
        '<dt>备用模型</dt><dd class="mono">' + esc(ep.fallback_model || '—') + '</dd><dt>并发</dt><dd class="num">' + ep.max_concurrency + '</dd></dl>' +
        '<div style="display:flex;gap:10px;align-items:center;margin-top:14px;flex-wrap:wrap"><button type="button" class="btn" id="probe"' + (ep.configured ? '' : ' disabled') + '>测试连接</button>' +
        '<span id="probe-out" class="muted" style="font-size:12px" aria-live="polite">' + (ep.configured ? '' : '请在 .env 中设置 LLM_BASE_URL、LLM_REVIEW_MODEL 和 LLM_API_KEY') + '</span></div></section>' +
      '<section class="card"><div class="card-h"><h2>质控规则熔断</h2><span class="side">同一规则连续 3 次被判为误报后只提示</span></div>' +
        ((d.breakers || []).length ? '<ul class="rows">' + d.breakers.map(b => '<li><div style="flex:1;min-width:0"><b class="mono">' + esc(b.rule) + '</b> ' + esc(b.title) +
          '<span class="sub">' + esc(b.study) + ' · 连续被拒 ' + b.rejects + ' / ' + b.limit + (b.tripped ? ' · <span class="err">已熔断</span>' : '') + '</span></div>' +
          (d.can_manage ? '<button type="button" class="btn btn-sm" data-rreset="' + esc(b.study + '|' + b.rule) + '">恢复</button>' : '') + '</li>').join('') + '</ul>'
          : '<p class="muted" style="margin:0">目前没有被判为误报的规则。</p>') + '</section>' +
      '<section class="card"><div class="card-h"><h2>权限模式</h2></div><ul class="rows">' +
        Object.entries(d.permission_modes).map(([k, v]) => '<li>' + (k === d.permission_mode ? IC.ok : '<span style="width:14px;flex-shrink:0"></span>') + '<span' + (k === d.permission_mode ? '' : ' class="muted"') + '>' + esc(v) + '</span></li>').join('') +
      '</ul></section>' +
      '<section class="card"><div class="card-h"><h2>演示数据</h2><span class="side">示例研究、人员与材料均为虚构</span></div><dl class="dl"><dt>种子锚定日</dt><dd class="mono">' + esc(d.seed.anchor) + '</dd><dt>平移到今天</dt><dd>' +
        (d.seed.shift_to_today ? '是（首次导入时平移日期）' : '否') + '</dd></dl>' +
        (d.can_manage ? '<p class="muted" style="font-size:12px;margin:12px 0 8px">一键重置：清空全部业务数据、稽查轨迹与上传的原件，重新导入示例数据。请先备份。演示缓存保留。</p>' +
          '<button type="button" class="btn btn-danger-text" data-reset="1"' + (d.jobs_running ? ' disabled title="有 AI 任务正在运行"' : '') + '>重置演示数据</button>'
          : '<p class="muted" style="font-size:12px;margin:12px 0 0">机构办身份可以一键重置演示数据。</p>') + '</section>' +
      '<section class="card"><div class="card-h"><h2>演示缓存</h2><span class="side">' + (d.cache.mode === 'on' ? '<span class="st st-ok">开启</span>' : '<span class="st st-muted">关闭</span>') + '</span></div>' +
        '<p class="muted" style="font-size:12px;margin:0 0 8px">同一份提示词复用上一次成功的回答：示例案例反复演示时结果稳定、不用等模型；仅当模型和输入一致时复用。命中时模型标签显示"（演示缓存）"，守卫与原句核对照常执行。</p>' +
        '<dl class="dl"><dt>已缓存</dt><dd class="num">' + d.cache.entries + ' 条</dd><dt>命中</dt><dd class="num">' + d.cache.hits + ' 次</dd></dl>' +
        (d.can_manage && d.cache.entries ? '<button type="button" class="btn btn-sm" data-cacheclear="1" style="margin-top:10px">清空缓存</button>' : '') + '</section>' +
    '</aside></div>';
}

export { vSettings };
