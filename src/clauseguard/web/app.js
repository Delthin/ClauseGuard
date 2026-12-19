/* ClauseGuard 多智能体合规修复工作台逻辑。原生 JS，无依赖。
   所有动态内容通过 createElement + textContent 写入，不使用 innerHTML（静态 SVG 图标除外）。
   数据全部来自后端真实事件与报告，前端不伪造任何过程或结果。

   信息架构：
   - 默认视图是流程总览：当前案例、运行身份、执行状态、结果事实、报告入口。
   - 阶段导航（检查 → 修复 → 宿主验收 → 审查 → 报告）承载真实顺序与状态，点开才进入阶段详情。
   - 阶段详情直接展示产出、条款依据、调用与交接；长会话原文按需读取。
   - 宿主验收是确定性关卡，不是第五个智能体；与独立审查相互独立。 */
'use strict';

(function () {
  const $ = (sel) => document.querySelector(sel);

  const API = {
    config: '/api/config',
    runs: '/api/runs',
  };

  const state = {
    initializing: true,
    config: null,
    preparation: null,
    run: null,             // { id, status, mode, case_id, created_at, error, events, report, preview }
    pollTimer: null,
    pollFailures: 0,
    creating: false,       // POST 返回前也锁定配置，防止重复启动或误触实时运行
    cancelling: false,
    runStartedAt: null,    // created_at 缺失时的客户端回退计时
    view: { type: 'setup' }, // setup | guide | overview | role | finding | call | acceptance
    configError: null,
    activeTab: 'evidence',
    openLogs: new Set(),   // 验收日志保持展开的 key
    openFolds: new Set(),  // 阶段详情内保持展开的折叠区 key
    stageSig: null,        // 主面板内容签名：未变化时轮询不重渲，避免打断阅读与焦点
    navSig: null,          // 阶段导航签名
    lastSrStatus: null,    // 上次向读屏播报的运行状态
  };

  // Terminal runs may contain only part of their artifacts after interruption.
  const artifactChecks = new Map();

  /* ---------- 中文标签映射（未知取值回退为原文） ---------- */

  const runStatusLabel = { queued: '排队中', running: '运行中', completed: '已完成', failed: '失败' };
  const outcomeLabel = { reviewed: '源码复核通过', verified: '已验证', no_findings: '无发现', needs_review: '需人工复核', failed: '运行失败' };
  const outcomeChip = { reviewed: 'ink', verified: 'ok', no_findings: 'ink', needs_review: 'warn', failed: 'bad' };
  const toolLabel = {
    list_files: '列出文件', read_file: '读取文件', search_text: '检索文本',
    write_file: '写入文件', replace_text: '替换文本', run_command: '执行命令',
    record_finding: '记录发现',
    read_baseline: '读取原始源码', read_evidence: '读取交接证据',
    submit_review: '提交独立审查', submit_report: '整理报告',
  };
  const evStatusLabel = { running: '执行中', completed: '完成', failed: '失败' };
  const modeLabel = { live: '实时', replay: '回放', deterministic: '确定性工具链' };
  const findingStatusLabel = { detected: '已检出', patched: '已修复', verified: '已验证', needs_review: '需人工复核' };
  const severityLabel = { high: '高', medium: '中', low: '低' };
  const verifyLabel = { passed: '通过', failed: '未通过', not_run: '未执行' };
  const testLabel = { pass: '通过', fail: '未通过', not_run: '未执行' };
  const kindLabel = { security: '安全', regression: '回归', original_regression: '原有测试' };
  const roleLabelFallback = { inspector: '检查员', repairer: '修复员', reviewer: '审查员', reporter: '报告员', host: '宿主' };
  const roleStageName = { inspector: '检查', repairer: '修复', reviewer: '审查', reporter: '报告' };
  const agentRunLabel = { running: '进行中', completed: '已完成', failed: '已失败' };
  const reviewDecisionLabel = { approve: '通过', request_changes: '打回修改', insufficient_evidence: '证据不足' };
  const reviewStatusLabel = { pending: '待提交', approve: '审查通过', request_changes: '打回修改', insufficient_evidence: '证据不足' };
  const evidenceSectionLabel = { audit: '审查发现', verification: '验收记录', changes: '源码变更', commands: '命令记录', review: '审查结论' };
  const phaseLabel = {
    start: '启动', sandbox: '沙箱准备', explore: '探查', finding: '记录发现',
    repair: '修复', verification: '独立验证', acceptance: '独立验收',
    review: '审查', report: '报告',
    agent_stage: '智能体阶段', handoff: '交接',
    repository: '仓库准备', scan: '定位证据', evidence: '证据复核',
  };

  const label = (map, v) => (v != null && v !== '' ? (Object.prototype.hasOwnProperty.call(map, v) ? map[v] : v) : '—');

  /* ---------- DOM 辅助（仅 textContent；静态图标为常量 SVG） ---------- */

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null && text !== '') n.textContent = text;
    return n;
  }

  const ICONS = {
    book: '<svg class="ic" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M8 3.5C6.3 2.4 4.2 2.2 2 2.7v9.5c2.2-.5 4.3-.3 6 .8m0-9.5c1.7-1.1 3.8-1.3 6-.8v9.5c-2.2-.5-4.3-.3-6 .8zm0 0V13" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></svg>',
    code: '<svg class="ic" viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M5 4L1.5 8 5 12m6-8l3.5 4-3.5 4M9 2.5l-2 11" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    terminal: '<svg class="ic" viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><rect x="1.5" y="2.5" width="13" height="11" rx="1" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M4 6l2 2-2 2m4 0h3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    check: '<svg class="ic" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    shield: '<svg class="ic" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M8 1.8l5 1.8v3.6c0 3.2-2.1 5.6-5 6.8-2.9-1.2-5-3.6-5-6.8V3.6z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>',
    chev: '<svg class="ic chev" viewBox="0 0 14 14" width="11" height="11" aria-hidden="true"><path d="M3.5 5.5l3.5 3.5 3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    dl: '<svg class="ic" viewBox="0 0 14 14" width="12" height="12" aria-hidden="true"><path d="M7 2v7M4 6.5L7 9.5l3-3M3 12h8" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    back: '<svg class="ic" viewBox="0 0 14 14" width="11" height="11" aria-hidden="true"><path d="M9.5 3.5L5.5 7l4 3.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    next: '<svg class="ic" viewBox="0 0 14 14" width="11" height="11" aria-hidden="true"><path d="M4.5 3.5L8.5 7l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    ext: '<svg class="ic" viewBox="0 0 14 14" width="11" height="11" aria-hidden="true"><path d="M6 3H3.5A1.5 1.5 0 002 4.5v6A1.5 1.5 0 003.5 12h6a1.5 1.5 0 001.5-1.5V8M8.5 2H12v3.5M12 2L7 7" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    inspect: '<svg class="ic" viewBox="0 0 16 16" width="19" height="19" aria-hidden="true"><circle cx="6.6" cy="6.6" r="4.4" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M9.9 9.9l4.2 4.2" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
    repair: '<svg class="ic" viewBox="0 0 16 16" width="19" height="19" aria-hidden="true"><path d="M3 13l6.3-6.3" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/><rect x="8.1" y="1.7" width="5.2" height="5.2" rx="1.3" transform="rotate(45 10.7 4.3)" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/></svg>',
    review: '<svg class="ic" viewBox="0 0 16 16" width="19" height="19" aria-hidden="true"><path d="M1.7 8C3.2 5.5 5.4 4.2 8 4.2c2.6 0 4.8 1.3 6.3 3.8C12.8 10.5 10.6 11.8 8 11.8 5.4 11.8 3.2 10.5 1.7 8z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><circle cx="8" cy="8" r="1.9" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>',
    report: '<svg class="ic" viewBox="0 0 16 16" width="19" height="19" aria-hidden="true"><path d="M4.3 1.8h4.8l3.5 3.4v9H4.3z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><path d="M9.1 1.8v3.4h3.5M6.4 8.7h3.9M6.4 11h2.6" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    clock: '<svg class="ic" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><circle cx="8" cy="8" r="5.7" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M8 5v3l2 1.4" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    dot: '<svg class="ic" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><circle cx="8" cy="8" r="2.3" fill="currentColor"/></svg>',
    failx: '<svg class="ic" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M4.7 4.7l6.6 6.6m0-6.6l-6.6 6.6" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/></svg>',
  };

  function icon(name) {
    const s = el('span');
    s.className = 'ic-w';
    s.innerHTML = ICONS[name]; // 常量图标，无模型内容
    return s;
  }

  function chip(text, variant) {
    return el('span', 'chip' + (variant ? ' chip-' + variant : ''), text);
  }

  function stamp(text, on) {
    return el('span', 'stamp' + (on ? ' is-on' : ''), text);
  }

  function metaRow(dt, valueNode) {
    const row = el('div');
    row.appendChild(el('dt', null, dt));
    const dd = el('dd');
    if (typeof valueNode === 'string') dd.textContent = valueNode;
    else if (valueNode) dd.appendChild(valueNode);
    else dd.textContent = '—';
    row.appendChild(dd);
    return row;
  }

  function stageSec(h) {
    const s = el('section', 'ssec');
    if (h) s.appendChild(el('h3', 'ssec-h', h));
    return s;
  }

  /* 折叠区：key 稳定，轮询重渲染间保持开合 */
  function fold(labelText, key, build) {
    const d = el('details', 'fold');
    d.dataset.fold = key;
    if (state.openFolds.has(key)) d.open = true;
    const sum = el('summary');
    sum.appendChild(el('span', null, labelText));
    sum.appendChild(icon('chev'));
    d.appendChild(sum);
    const body = el('div', 'fold-body');
    build(body);
    d.appendChild(body);
    return d;
  }

  /* ---------- 格式化 ---------- */

  function fmtTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    const p = (n) => String(n).padStart(2, '0');
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  function fmtDur(ms) {
    const s = Math.max(0, Math.floor(ms / 1000));
    const m = Math.floor(s / 60);
    const p = (n) => String(n).padStart(2, '0');
    return p(m) + ':' + p(s % 60);
  }

  function fmtSec(v) {
    const s = Number(v);
    if (!isFinite(s) || s < 0) return '—';
    if (s < 60) return (Math.round(s * 10) / 10) + 's';
    return fmtDur(s * 1000);
  }

  function timeDiffSec(startISO, endISO) {
    const a = startISO ? Date.parse(startISO) : NaN;
    const b = endISO ? Date.parse(endISO) : (busy() ? Date.now() : NaN);
    if (!isFinite(a) || !isFinite(b) || b < a) return null;
    return Math.round((b - a) / 1000);
  }

  function shortSha(s) {
    return typeof s === 'string' && s.length > 12 ? s.slice(0, 12) : (s || '');
  }

  function cmdString(args, result) {
    const sources = [];
    if (Array.isArray(args) || typeof args === 'string') sources.push(args);
    else if (args && typeof args === 'object') {
      sources.push(args.command, args.cmd, args.arguments);
    }
    if (result && typeof result === 'object') sources.push(result.command, result.arguments);
    for (const s of sources) {
      if (typeof s === 'string' && s) return s;
      if (Array.isArray(s) && s.length) return s.map(String).join(' ');
    }
    return '';
  }

  /* ---------- 请求 ---------- */

  async function fetchJSON(url, opts) {
    const res = await fetch(url, opts);
    let body = null;
    try { body = await res.json(); } catch (_) { /* 非 JSON 响应 */ }
    if (!res.ok) {
      const msg = body && (body.error || body.detail || body.message);
      const err = new Error(msg ? String(msg) : 'HTTP ' + res.status);
      err.status = res.status;
      throw err;
    }
    return body;
  }

  /* ---------- 后端连接提示 ---------- */

  function showConnBanner(text) {
    $('#connText').textContent = text;
    $('#connBanner').hidden = false;
  }

  function hideConnBanner() { $('#connBanner').hidden = true; }

  /* ---------- 配置 ---------- */

  async function loadConfig() {
    $('#setEnv').replaceChildren(el('p', 'rail-loading', '正在读取配置…'));
    try {
      const cfg = await fetchJSON(API.config);
      state.config = cfg;
      state.configError = null;
      hideConnBanner();
      renderEnv(cfg);
      renderCases(cfg);
      renderMode(cfg);
      syncRunControls();
      renderIdentity();
      renderFlowNav(true);
      renderStage(true);
      dispatchRenderEvent();
    } catch (e) {
      state.configError = e.message;
      renderStage(true);
      $('#setEnv').replaceChildren(el('span', 'repo-note', '配置读取失败。'));
      showConnBanner('无法读取后端配置（' + e.message + '）。请确认服务已启动。');
      $('#runBtn').disabled = true;
      $('#runHint').textContent = '配置读取失败，暂无法运行。请确认服务已启动后重试。';
    }
  }

  function renderEnv(cfg) {
    const box = $('#setEnv');
    const basis = $('#basisRepo');
    const basisSection = $('#basisSec');
    if (basisSection) basisSection.hidden = state.view.type === 'prepare';
    box.replaceChildren();

    const caseId = (state.view.type === 'setup' ? currentCase() : state.run && state.run.case_id) || currentCase() || (cfg && cfg.default_case);
    const selectedCase = cfg && (cfg.cases || []).find(c => c.id === caseId);
    const repo = selectedCase ? (selectedCase.repository || { name: selectedCase.name, teaching_project: true }) : ((cfg && cfg.repository) || {});

    // 设置抽屉：一行紧凑（名称 + 短提交）
    const line = el('div', 'repo-line');
    const name = el('span', 'repo-name');
    if (repo.url && /^https?:\/\//.test(repo.url)) {
      const a = el('a', null, repo.name || repo.url);
      a.href = repo.url;
      a.target = '_blank';
      a.rel = 'noopener';
      name.appendChild(a);
    } else {
      name.textContent = repo.name || '仓库信息未提供';
    }
    line.appendChild(name);
    if (repo.commit) {
      const c = el('span', 'repo-commit', 'commit ' + shortSha(repo.commit));
      c.title = repo.commit;
      line.appendChild(c);
    }
    if (repo.teaching_project) line.appendChild(el('span', 'repo-note', '教学演示项目'));
    box.appendChild(line);

    const sandbox = cfg && cfg.sandbox;
    if (sandbox) {
      const sline = el('p', 'sandbox-line' + (sandbox.available === false ? ' is-off' : ''));
      sline.appendChild(document.createTextNode('安全沙箱：'));
      sline.appendChild(el('span', 'mono', sandbox.backend || '未知后端'));
      if (sandbox.available === false) {
        sline.appendChild(document.createTextNode(sandbox.reason ? '（不可用 · ' + sandbox.reason + '）' : '（不可用）'));
      }
      box.appendChild(sline);
    }

    const std = (selectedCase && selectedCase.standard) || (cfg && cfg.standard) || {};
    const stdName = [std.name, std.version].filter(Boolean).join(' ') || '标准信息未提供';
    box.appendChild(el('p', 'std-name', stdName));
    const reqs = [...(std.requirements || []), ...(std.review_requirements || [])];
    if (reqs.length) {
      const wrap = el('div', 'std-reqs');
      reqs.forEach((r) => {
        const c = stamp(r.id || '');
        if (r.title) c.title = r.title;
        wrap.appendChild(c);
      });
      box.appendChild(wrap);
    }

    // 依据折叠区：完整信息
    if (basis) {
      basis.replaceChildren();
      const bname = el('p', 'repo-name');
      bname.textContent = repo.name || '仓库信息未提供';
      basis.appendChild(bname);
      if (repo.url && /^https?:\/\//.test(repo.url)) {
        const a = el('a', null, repo.url);
        a.href = repo.url;
        a.target = '_blank';
        a.rel = 'noopener';
        basis.appendChild(a);
      }
      if (repo.commit) basis.appendChild(el('p', 'repo-commit mono', repo.commit));
      if (repo.teaching_project) basis.appendChild(el('p', 'repo-note', '教学演示项目。'));
    }

    const bstd = $('#basisStd');
    if (bstd) {
      bstd.replaceChildren();
      bstd.appendChild(el('p', 'std-name', stdName));
      if (reqs.length) {
        const bwrap = el('div', 'std-reqs');
        reqs.forEach((r) => {
          const c = stamp(r.id || '');
          if (r.title) c.title = r.title;
          bwrap.appendChild(c);
        });
        bstd.appendChild(bwrap);
        reqs.forEach((r) => {
          if (r.text) {
            const d = el('details', 'std-req-detail');
            d.appendChild(el('summary', null, '条款原文 ' + (r.id || '')));
            d.appendChild(el('p', null, r.text));
            bstd.appendChild(d);
          }
        });
      }
    }
  }

  function visibleCases(cfg) {
    return ((cfg && Array.isArray(cfg.cases)) ? cfg.cases : []).filter(c=>!c.repository?.project_id || !(cfg.projects||[]).some(p=>p.id===c.repository.project_id) || (cfg.projects||[]).some(p=>p.id===c.repository.project_id && p.case_id===c.id));
  }

  function renderCases(cfg) {
    const sec = $('#setCaseSec');
    const box = $('#caseSelect');
    const cases = visibleCases(cfg);
    if (!cases.length) { sec.hidden = true; return; }
    sec.hidden = false;
    let def = currentCase() || cfg.default_case;
    const previous=(cfg.cases||[]).find(c=>c.id===def);
    const project=(cfg.projects||[]).find(p=>p.id===previous?.repository?.project_id);
    if(project)def=project.case_id;
    box.replaceChildren();
    cases.forEach((c, i) => {
      const option = el('option', null, c.name || c.id || '未命名案例');
      option.value = c.id || '';
      option.selected = (def && c.id === def) || (!def && i === 0);
      if (c.description) option.title = c.description;
      box.appendChild(option);
    });
  }

  function currentCase() {
    const select = $('#caseSelect');
    return select && select.value ? select.value : null;
  }

  function caseName(id) {
    if (id == null) return '';
    const cases = (state.config && state.config.cases) || [];
    const hit = cases.find(c => c.id === id);
    return (hit && (hit.name || hit.id)) || String(id);
  }

  function renderMode(cfg) {
    const live = $('#modeLive');
    const rep = $('#modeReplay');
    const note = $('#modeNote');
    const selected = cfg && (cfg.cases || []).find(c => c.id === currentCase());
    const liveOk = !(cfg && cfg.live_available === false) && !(selected && selected.input_available === false);
    const replayOk = !!(selected ? selected.replay_available : cfg && cfg.replay_available);
    live.disabled = !liveOk;
    rep.disabled = !replayOk;
    note.hidden = true;
    note.replaceChildren();
    let noteText = '';
    if (!liveOk) {
      const sandbox = cfg && cfg.sandbox;
      noteText = selected && selected.input_available === false ? '输入快照不可用，已有结果仍可回放。'
        : '实时运行不可用：' + (cfg.live_disabled_reason || sandbox && sandbox.reason || '请检查模型配置与执行环境。');
    } else if (!replayOk) {
      noteText = '暂无已保存的真实运行可回放。';
    }
    if (noteText) { note.textContent = noteText; note.hidden = false; }
    rep.checked = replayOk && (cfg.default_mode === 'replay' || !liveOk);
    live.checked = liveOk && !rep.checked;
  }

  function currentMode() {
    const checked = document.querySelector('input[name="mode"]:checked');
    return checked && !checked.disabled ? checked.value : null;
  }

  /* ---------- 最近一次运行 ---------- */

  async function loadLatest() {
    let data = null;
    try {
      data = await fetchJSON(API.runs + '/latest');
    } catch (e) {
      if (e.status !== 404) return; // 连接问题已由配置阶段或轮询处理
      return;
    }
    if (!data || !data.id) return;
    document.querySelectorAll('input[name="mode"]').forEach(n => { if (n.value === data.mode && !n.disabled) n.checked = true; });
    const caseSelect = $('#caseSelect');
    if (caseSelect && Array.from(caseSelect.options).some(n => n.value === data.case_id)) caseSelect.value = data.case_id;
    state.run = data;
    state.view = { type: ['queued', 'running'].includes(data.status) ? 'overview' : 'setup' };
    resetTick();
    if (data.status === 'queued' || data.status === 'running') startPolling();
    renderAll(true);
  }

  /* ---------- 启动与轮询 ---------- */

  async function startRun(resumeFrom) {
    const previousId = typeof resumeFrom === 'string' ? resumeFrom : null;
    if (state.initializing || busy() || state.creating || !state.config) return;
    const mode = previousId ? 'live' : currentMode();
    const caseId = previousId ? state.run.case_id : currentCase();
    const selectedCase = (state.config.cases || []).find(c => c.id === caseId);
    if (!mode || !selectedCase || (mode === 'live' && state.config.live_available === false) || (mode === 'replay' && !selectedCase.replay_available)) return;
    state.creating = true;
    syncRunControls();
    renderStage(true);
    $('#runHint').textContent = '正在创建任务…';
    try {
      const res = await fetchJSON(API.runs, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode, case_id: caseId, ...(previousId ? {resume_from: previousId} : {}) }),
      });
      state.creating = false;

      state.openFolds.clear();
      state.openLogs.clear();
      state.run = { id: res.id, status: 'queued', mode, case_id: caseId, events: [] };
      state.view = { type: 'overview' };
      state.runStartedAt = Date.now();
      closeSettings();
      resetTick();
      renderAll(true);
      startPolling();
    } catch (e) {
      state.creating = false;
      syncRunControls();
      renderStage(true);
      showConnBanner('无法创建任务（' + e.message + '）。');
      $('#runHint').textContent = '任务创建失败，可重试。';
    }
  }

  async function cancelRun() {
    const run = state.run;
    if (!busy() || state.cancelling || run.cancel_requested) return;
    state.cancelling = true;
    syncRunControls();
    try {
      await fetchJSON(API.runs + '/' + encodeURIComponent(run.id) + '/cancel', { method: 'POST' });
      if (state.run && state.run.id === run.id) state.run.cancel_requested = true;
    } catch (e) {
      showConnBanner('取消请求未确认（' + e.message + '），正在核对任务状态。');
    } finally {
      state.cancelling = false;
      renderAll();
      startPolling();
    }
  }

  function startPolling() {
    stopPolling();
    state.pollFailures = 0;
    state.pollTimer = setTimeout(pollOnce, 1000);
  }

  function stopPolling() {
    if (state.pollTimer != null) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  async function pollOnce() {
    const run = state.run;
    if (!run || !run.id) return;
    try {
      const data = await fetchJSON(API.runs + '/' + encodeURIComponent(run.id));
      state.pollFailures = 0;
      hideConnBanner();
      state.run = data;
      renderAll();
      if (data.status === 'queued' || data.status === 'running') {
        state.pollTimer = setTimeout(pollOnce, 1000);
      }
    } catch (e) {
      state.pollFailures += 1;
      if (state.pollFailures >= 3) {
        showConnBanner('与后端连接中断（' + e.message + '），正在重试…');
      }
      if (state.pollFailures >= 15) {
        stopPolling();
        syncRunControls();
        showConnBanner('与后端连接中断，已停止轮询。可点击重试。');
        return;
      }
      state.pollTimer = setTimeout(pollOnce, 1000);
    }
  }

  $('#connRetry').addEventListener('click', () => {
    hideConnBanner();
    state.pollFailures = 0;
    loadConfig();
    if (state.run && (state.run.status === 'queued' || state.run.status === 'running')) {
      startPolling();
    }
  });

  /* 运行时长计时：基于后端 created_at，缺失时回退客户端计时 */
  let tickTimer = null;

  function runStartMs() {
    const run = state.run;
    if (!run) return null;
    if (run.created_at) {
      const t = new Date(run.created_at).getTime();
      if (!isNaN(t)) return t;
    }
    return state.runStartedAt;
  }

  function resetTick() {
    if (tickTimer != null) { clearInterval(tickTimer); tickTimer = null; }
    if (state.run && (state.run.status === 'queued' || state.run.status === 'running')) {
      tickTimer = setInterval(updateLiveBits, 1000);
    }
  }

  /* ---------- 数据访问 ---------- */

  function report() {
    const run = state.run;
    if (!run) return null;
    return run.report || run.preview || null;
  }

  function findings() {
    const r = report();
    return (r && Array.isArray(r.findings)) ? r.findings : [];
  }

  function busy() {
    const run = state.run;
    return !!(run && (run.status === 'queued' || run.status === 'running'));
  }

  /* ---------- 多智能体协作数据访问 ---------- */

  function collab() {
    const r = report();
    return (r && r.collaboration && typeof r.collaboration === 'object') ? r.collaboration : null;
  }

  function reviewStatusText(c) {
    if (!c || c.review_status == null) return '未提供当前结论';
    if (c.review_status === 'pending' && Array.isArray(c.reviews) && c.reviews.length) return '需重新审查';
    return label(reviewStatusLabel, c.review_status);
  }

  function collabRoles() {
    const c = collab();
    return (c && Array.isArray(c.roles)) ? c.roles : [];
  }

  function roleLabel(id) {
    if (!id) return '';
    const role = collabRoles().find((x) => x && x.id === id);
    return (role && role.label) || roleLabelFallback[id] || id;
  }

  function roleRuns(id) {
    const c = collab();
    return (c && Array.isArray(c.runs)) ? c.runs.filter((x) => x && x.role === id) : [];
  }

  function roleToolsCalled(id) {
    return roleRuns(id).reduce((n, x) => n + (Number(x.tools_called) || 0), 0);
  }

  function latestRunOf(id) {
    const runs = roleRuns(id);
    return runs.length ? runs[runs.length - 1] : null;
  }

  function currentRoleId() {
    const c = collab();
    if (!c || !Array.isArray(c.runs)) return null;
    for (let i = c.runs.length - 1; i >= 0; i--) {
      if (c.runs[i] && c.runs[i].status === 'running') return c.runs[i].role;
    }
    return null;
  }

  function handoffListOf() {
    const c = collab();
    return (c && Array.isArray(c.handoffs)) ? c.handoffs : [];
  }

  function clipText(s, n) {
    const t = String(s == null ? '' : s);
    return t.length > n ? t.slice(0, n) + '…' : t;
  }

  function buildCalls(run) {
    const events = (run && Array.isArray(run.events)) ? run.events : [];
    const calls = [];
    const rows = [];
    const byId = new Map();
    let seq = 0;
    events.forEach((ev) => {
      if (ev && ev.tool && ev.call_id != null) {
        const key = 'c:' + String(ev.call_id);
        let c = byId.get(key);
        if (!c) {
          seq += 1;
          c = {
            kind: 'call', key, seq, tool: ev.tool,
            start: ev, end: null, status: 'running',
            args: null, result: null, title: ev.title || '', time: ev.time,
            actor: ev.actor || null, agent_label: ev.agent_label || null,
          };
          byId.set(key, c);
          calls.push(c);
        }
        if (ev.status === 'running') {
          c.start = ev;
          if (ev.arguments != null) c.args = ev.arguments;
        } else {
          c.end = ev;
          if (ev.arguments != null && c.args == null) c.args = ev.arguments;
          if (ev.result !== undefined) c.result = ev.result;
          c.status = ev.status === 'failed' ? 'failed' : 'done';
        }
        c.tool = ev.tool || c.tool;
        if (ev.actor && !c.actor) c.actor = ev.actor;
        if (ev.agent_label && !c.agent_label) c.agent_label = ev.agent_label;
        c.title = (c.end && c.end.title) || c.start.title || c.title;
        c.time = c.start.time || c.time;
      } else if (ev && ev.tool) {
        seq += 1;
        const c = {
          kind: 'call', key: 'n:' + seq, seq, tool: ev.tool,
          start: ev, end: ev.status === 'running' ? null : ev,
          status: ev.status === 'running' ? 'running' : (ev.status === 'failed' ? 'failed' : 'done'),
          args: ev.arguments != null ? ev.arguments : null,
          result: ev.result !== undefined ? ev.result : null,
          title: ev.title || '', time: ev.time,
          actor: ev.actor || null, agent_label: ev.agent_label || null,
        };
        calls.push(c);
      }
    });
    if (run && ['completed', 'failed'].includes(run.status)) {
      calls.forEach(c => { if (!c.end) c.status = 'interrupted'; });
    }
    return { rows, calls };
  }

  function callDuration(c) {
    if (c.result && c.result.duration_s != null) return c.result.duration_s;
    return timeDiffSec(c.start && c.start.time, c.end && c.end.time);
  }

  function callSummary(c) {
    const args = c.args || {};
    const a = (typeof args === 'object' && args) || {};
    switch (c.tool) {
      case 'list_files': return a.path || '列出文件';
      case 'read_file': return a.path || '';
      case 'search_text': return [a.query != null ? a.query : a.pattern, a.path].filter(Boolean).join(' · ');
      case 'write_file': return a.path || '';
      case 'replace_text': return a.path || '';
      case 'run_command': return cmdString(c.args, c.result);
      case 'record_finding': return c.title || '记录发现';
      case 'read_baseline': return a.path || '';
      case 'read_evidence': return a.section != null ? label(evidenceSectionLabel, a.section) : '';
      case 'submit_review': return (c.result && c.result.decision) ? label(reviewDecisionLabel, c.result.decision) : (c.title || '');
      case 'submit_report': return c.title || '整理报告';
      default: return c.title || '';
    }
  }

  function latestCall() {
    const { calls } = buildCalls(state.run);
    return calls.length ? calls[calls.length - 1] : null;
  }

  function findCall(key) {
    const { calls } = buildCalls(state.run);
    return calls.find((c) => c.key === key) || null;
  }

  /* ---------- 流程结构：检查 → 修复 → 宿主验收 → 审查 → 报告 ---------- */

  function flowRoleIds() {
    const c = collab();
    // 已有记录不能借配置里的四角色补造协作历史。
    if (state.run && report() && !c) return [];
    if (c && Array.isArray(c.roles) && c.roles.length) return c.roles.filter(Boolean).map(r => r.id);
    const cfgC = state.config && state.config.collaboration;
    if (cfgC && Array.isArray(cfgC.roles) && cfgC.roles.length) return cfgC.roles.map(r => r.id);
    return [];
  }

  function flowEntries() {
    const ids = flowRoleIds();
    const out = [];
    ids.forEach((id, i) => {
      out.push({ kind: 'role', id });
      if (id === 'repairer' && ids[i + 1] === 'reviewer') out.push({ kind: 'gate' });
    });
    return out;
  }

  function entryLabel(e) {
    return e.kind === 'gate' ? '宿主验收' : (roleStageName[e.id] || roleLabel(e.id) || e.id);
  }

  function entryIndex(view) {
    const entries = flowEntries();
    if (!view) return -1;
    if (view.type === 'acceptance') return entries.findIndex(e => e.kind === 'gate');
    if (view.type === 'role') return entries.findIndex(e => e.kind === 'role' && e.id === view.id);
    return -1;
  }

  /* 宿主验收门状态（确定性，独立于协作审查） */
  function gateInfo() {
    const r = report();
    const ind = r && r.independent ? r.independent : null;
    const before = ind && ind.before ? ind.before : null;
    const after = ind && ind.after ? ind.after : null;
    const scoreOf = (d) => {
      if (!d || d.status === 'not_run' || (d.checks_total == null && d.checks_passed == null)) return null;
      return (d.checks_passed != null ? d.checks_passed : '—') + '/' + (d.checks_total != null ? d.checks_total : '—');
    };
    const sb = scoreOf(before);
    const sa = scoreOf(after);
    let pass = false;
    let bad = false;
    const notRun = !after || after.status === 'not_run';
    if (!notRun) {
      pass = after.status === 'passed'
        && Number(after.checks_total) > 0
        && Number(after.checks_passed) === Number(after.checks_total)
        && (after.command || after).returncode === 0;
      bad = !pass && (after.status === 'failed' || ((after.command || after).returncode != null && Number((after.command || after).returncode) !== 0));
    }
    const sourceReview=r?.input_profile==='source-review';
    return { before, after, sb, sa, pass, bad, sourceReview, integrityChecked:sourceReview&&r.verification?.integrity_status==='passed'&&!r.verification?.stale, waiting: !sourceReview&&notRun&&busy(), notRun };
  }

  function reviewChip(c) {
    const st = c.review_status;
    if (st == null) return chip('—', 'off');
    if (st === 'approve') return chip(reviewStatusLabel.approve, 'ink');
    if (st === 'request_changes' || st === 'insufficient_evidence') return chip(reviewStatusLabel[st], 'warn');
    return chip(label(reviewStatusLabel, st), 'off');
  }

  /* ---------- 渲染：顶栏运行身份 ---------- */

  function renderIdentity() {
    const run = state.view.type === 'setup' ? null : state.run;
    const modeEl = $('#idMode');
    const caseEl = $('#idCase');
    const stEl = $('#idStatusText');
    const elapsedEl = $('#idElapsed');
    const basisView = $('#basisSec');
    if (basisView) basisView.hidden = state.view.type === 'prepare';

    if (state.view.type === 'prepare') {
      modeEl.hidden = true; caseEl.hidden = true;
      stEl.textContent = state.preparation && state.preparation.preview ? '范围待确认' : '准备输入';
      stEl.parentElement.classList.remove('is-running', 'is-fail');
      stEl.title = ''; elapsedEl.textContent = ''; announceStatus(stEl.textContent); return;
    }

    if (!run) {
      const mode = currentMode();
      modeEl.hidden = !mode;
      modeEl.textContent = mode ? '待运行 · ' + label(modeLabel, mode) : '';
      modeEl.classList.toggle('is-replay', mode === 'replay');
      modeEl.title = mode === 'replay' ? '将回放已保存的真实运行，不调用模型' : '将实时调用模型运行';
      const id = currentCase();
      caseEl.hidden = !id;
      caseEl.textContent = caseName(id);
      stEl.textContent = '仓库与依据';
      stEl.parentElement.classList.remove('is-running', 'is-fail');
      stEl.title = '';
      elapsedEl.textContent = '';
      announceStatus('选择仓库与审查依据');
      return;
    }
    modeEl.hidden = false;
    modeEl.textContent = label(modeLabel, run.mode);
    modeEl.classList.toggle('is-replay', run.mode === 'replay');
    modeEl.title = run.mode === 'replay' ? '回放已保存的真实运行，不调用模型' : '实时调用模型运行';
    caseEl.hidden = false;
    const nameSpan = el('span', 'case-name', caseName(run.case_id));
    caseEl.replaceChildren(el('span', 'ic', '案例'), nameSpan);

    stEl.title = '';
    if (busy() && run.cancel_requested) {
      stEl.textContent = '正在取消并保存证据…';
    } else if (run.status === 'failed' && run.error) {
      stEl.textContent = '失败 · ' + clipText(run.error, 60);
    } else {
      stEl.textContent = label(runStatusLabel, run.status);
    }
    stEl.parentElement.classList.toggle('is-running', run.status === 'running');
    stEl.parentElement.classList.toggle('is-fail', run.status === 'failed');

    if (busy()) {
      elapsedEl.textContent = runStartMs() ? fmtDur(Date.now() - runStartMs()) : '';
    } else {
      elapsedEl.textContent = '';
    }
    announceStatus(run.status === 'failed' && run.error ? '运行失败' : label(runStatusLabel, run.status));
  }

  /* 读屏播报：仅在状态实际变化时更新 */
  function announceStatus(text) {
    if (state.lastSrStatus === text) return;
    state.lastSrStatus = text;
    const live = $('#srStatus');
    if (live) live.textContent = text;
  }

  /* 每秒更新：顶栏计时 + 总览 live 行（直接改文本，不重渲面板） */
  function updateLiveBits() {
    const run = state.run;
    if (run && busy()) {
      const e = $('#idElapsed');
      if (e) e.textContent = runStartMs() ? fmtDur(Date.now() - runStartMs()) : '';
    }
    const liveText = $('#ovLiveText');
    if (liveText) liveText.textContent = liveLineText();
  }

  function liveLineText() {
    const run = state.run;
    if (!run) return '等待运行';
    if (busy() && run.cancel_requested) return '正在停止执行并保存已有证据…';
    if (run.status === 'queued') return '排队中…';
    if (run.status === 'running') {
      const c = latestCall();
      const el0 = fmtDur(Date.now() - (runStartMs() || Date.now()));
      const cur = collab() ? currentRoleId() : null;
      return '运行中 ' + el0 + (cur ? ' · ' + roleLabel(cur) : '') + (c ? ' · ' + label(toolLabel, c.tool) + (callSummary(c) ? ' · ' + callSummary(c) : '') : '');
    }
    if (run.status === 'completed') {
      return (run.mode === 'replay' ? '回放结束 · ' : '') + (run.report?.input_profile==='source-review'?'源码复核完成；人工待办与运行证据分别列出。':'智能体已结束，结论以宿主独立验收为准');
    }
    return '运行失败' + (run.error ? ' · ' + run.error : '');
  }

  /* ---------- 渲染：运行控件 ---------- */

  function syncRunControls() {
    const run = state.run;
    const isBusy = busy();
    const locked = isBusy || state.creating;
    const btn = $('#runBtn');
    const selectedCase = state.config && (state.config.cases || []).find(c => c.id === currentCase());
    const liveOk = state.config ? state.config.live_available !== false && !(selectedCase && selectedCase.input_available === false) : true;
    const replayOk = state.config ? (selectedCase ? selectedCase.replay_available !== false : !!state.config.replay_available) : true;
    $('#modeLive').disabled = locked || !liveOk;
    $('#modeReplay').disabled = locked || !replayOk;
    if (!locked && !liveOk && replayOk) $('#modeReplay').checked = true;
    if (!locked && !replayOk && liveOk) $('#modeLive').checked = true;
    $('#caseSelect').disabled = locked;
    $('#prepareBtn').disabled = locked;
    btn.disabled = locked || !state.config;
    btn.hidden = state.view.type === 'setup' && !isBusy;
    const cancelBtn = $('#cancelBtn');
    cancelBtn.hidden = !isBusy || run.mode === 'replay';
    cancelBtn.disabled = state.cancelling || !!(run && run.cancel_requested);
    cancelBtn.textContent = cancelBtn.disabled ? '正在取消…' : '取消任务';

    btn.classList.toggle('is-running', isBusy);

    const mode = currentMode();
    if (state.creating) {
      btn.textContent = '正在创建…';
    } else if (isBusy) {
      btn.textContent = (run && run.mode === 'replay' ? '回放' : '运行') + '中…';
    } else {
      btn.textContent = state.view.type === 'setup' ? '仓库与依据' : '新任务';
    }

    if (isBusy) {
      $('#runHint').textContent = '当前任务' + label(modeLabel, run.mode) + '中，案例与模式已锁定。';
    } else if (!state.creating && state.config) {
      const hint = $('#runHint');
      let text = !mode ? '当前没有可用的执行模式。' : mode === 'replay'
        ? '回放已保存的真实运行 · 不调用模型、不执行测试'
        : '实时运行 · 调用真实模型，四个角色顺序接力';
      if (run && (run.mode !== mode || (run.case_id != null && currentCase() != null && run.case_id !== currentCase()))) {
        text += '。注意：当前屏幕显示的仍是上一次运行（' + label(modeLabel, run.mode) + ' · ' + caseName(run.case_id) + '）。';
      }
      hint.textContent = text;
    }
  }

  /* ---------- 渲染：阶段导航 ---------- */

  function nodeFact(id, latest, done) {
    const r = state.run && state.run.report;
    const c = collab();
    if (done && r) {
      if (id === 'inspector' && Array.isArray(r.findings)) return '发现 ' + r.findings.length + ' 项';
      if (id === 'repairer' && Array.isArray(r.changes)) return '变更 ' + r.changes.filter(x => x && x.patch).length + ' 个文件';
      if (id === 'reviewer' && c) {
        return reviewStatusText(c);
      }
      if (id === 'reporter') return '报告已整理';
    }
    if (latest && latest.status === 'running') {
      const n = roleToolsCalled(id);
      return '执行中' + (n ? ' · ' + n + ' 次调用' : '');
    }
    if (latest && latest.status === 'failed') return '失败';
    if (latest && latest.status === 'completed') {
      const n = roleToolsCalled(id);
      return '已完成' + (n ? ' · ' + n + ' 次调用' : '');
    }
    return '未开始';
  }

  function renderFlowNav(force) {
    const nav = $('#flowNav');
    nav.hidden = ['setup', 'prepare', 'history', 'adoption'].includes(state.view.type);
    if (nav.hidden) { state.navSig = 'journey'; return; }
    const run = state.run;
    const entries = flowEntries();

    if (!entries.length) {
      const c = collab();
      if (run && report() && !c) {
        // 无协作数据的旧记录：如实标注单智能体，不虚构角色
        nav.replaceChildren();
        const line = el('div', 'fn-legacy');
        line.appendChild(chip('单智能体', 'off'));
        line.appendChild(el('span', 'team-legacy-txt', run.mode === 'replay'
          ? '该录制来自单智能体版本，四个协作角色未参与。'
          : '本次运行为单智能体模式，无协作分工。'));
        nav.appendChild(line);
        state.navSig = 'legacy';
        return;
      }
      nav.replaceChildren();
      state.navSig = 'empty';
      return;
    }

    const cur = collab() ? currentRoleId() : null;
    const gate = gateInfo();
    const parts = [];
    const strip = el('div', 'fnav');
    const view = state.view;
    let context = view;
    while (context.back && context.type !== 'role' && context.type !== 'acceptance') context = context.back;
    const current = context.type === 'role' ? context.id : cur;

    entries.forEach((e, i) => {
      let node;
      if (e.kind === 'gate') {
        node = el('button', 'fn-gate fn-gate-dash');
        node.type = 'button';
        if (gate.pass) node.classList.add('is-pass');
        else if (gate.bad) node.classList.add('is-bad');
        if (view.type === 'acceptance') {
          node.classList.add('is-selected');
          node.setAttribute('aria-current', 'step');
        }
        const top = el('span', 'fn-gate-top');
        top.appendChild(icon(gate.pass ? 'check' : 'shield'));
        top.appendChild(el('span', null, gate.sourceReview?'完整性核对':'宿主验收'));
        node.appendChild(top);
        let scoreTxt = gate.sourceReview?(gate.integrityChecked?'已核对':'待核对'):'未执行';
        if (gate.sa != null) scoreTxt = (gate.sb != null ? gate.sb + ' → ' : '') + gate.sa;
        else if (gate.waiting) scoreTxt = '修复后执行';
        node.appendChild(el('span', 'fn-gate-score', scoreTxt));
        node.setAttribute('aria-label', (gate.sourceReview?'源码完整性核对，':'宿主独立验收，')
          + (gate.sourceReview?scoreTxt:gate.sa != null ? '修复前 ' + (gate.sb || '—') + '，修复后 ' + gate.sa
            : gate.waiting ? '等待修复完成后执行' : '未执行'));
        node.addEventListener('click', () => selectAcceptance());
        parts.push('gate:' + (gate.pass ? 'P' : gate.bad ? 'B' : gate.sa || '-') + ':' + gate.sa + ':' + gate.sb + ':' + (view.type === 'acceptance' ? 1 : 0));
      } else {
        const runs = roleRuns(e.id);
        const latest = runs.length ? runs[runs.length - 1] : null;
        const st = latest ? latest.status : null;
        node = el('button', 'fn-node');
        node.type = 'button';
        if (st === 'completed') node.classList.add('is-done');
        else if (st === 'running') node.classList.add('is-running');
        else if (st === 'failed') node.classList.add('is-fail');
        else node.classList.add('is-pending');
        if (context.type === 'role' && context.id === e.id) node.classList.add('is-selected');
        if (view.type !== 'acceptance' && current === e.id) node.setAttribute('aria-current', 'step');

        const dot = el('span', 'fn-dot');
        if (st === 'completed') dot.appendChild(icon('check'));
        node.appendChild(dot);

        const txt = el('span', 'fn-txt');
        txt.appendChild(el('span', 'fn-name', entryLabel(e)));
        txt.appendChild(el('span', 'fn-sub', nodeFact(e.id, latest, st === 'completed')));
        node.appendChild(txt);

        if (latest && latest.attempt != null && Number(latest.attempt) > 1) {
          node.appendChild(el('span', 'fn-att', '第 ' + latest.attempt + ' 次'));
        }
        const name = roleLabel(e.id);
        node.setAttribute('aria-label', name + '，' + nodeFact(e.id, latest, st === 'completed') + '，点击查看阶段详情');
        node.addEventListener('click', () => selectRole(e.id));
        parts.push(e.id + ':' + (st || '-') + ':' + nodeFact(e.id, latest, st === 'completed') + ':' + (latest && latest.attempt || 1) + ':' + (view.type === 'role' && view.id === e.id ? 1 : 0) + ':' + (cur === e.id ? 1 : 0));
      }
      strip.appendChild(node);

      if (i < entries.length - 1) {
        const link = el('span', 'fn-link');
        const line = el('span', 'fn-link-line');
        link.appendChild(line);
        // 下一阶段已开始（或已完成）→ 该段进度轨道填色
        const next = entries[i + 1];
        const nextStarted = next.kind === 'gate'
          ? !!(gateInfo().sb != null || gateInfo().sa != null)
          : roleRuns(next.id).length > 0;
        if (nextStarted) link.classList.add('is-done');
        link.setAttribute('aria-hidden', 'true');
        strip.appendChild(link);
        parts.push('L' + (nextStarted ? 1 : 0));
      }
    });

    const sig = parts.join('|');
    if (!force && sig === state.navSig) return;
    state.navSig = sig;
    const restore = preserveFocus(nav);
    nav.replaceChildren(strip);
    restore();
  }

  /* ---------- 视图导航 ---------- */

  function notifyView() {
    document.dispatchEvent(new CustomEvent('cg:view', { detail: state.view }));
  }

  function dispatchRenderEvent() {
    document.dispatchEvent(new CustomEvent('cg:render', {
      detail: { runId: (state.run && state.run.id) || null, status: (state.run && state.run.status) || null }
    }));
  }

  function focusViewContext(target) {
    if (target) target.focus({ preventScroll: true });
    const nav = $('#flowNav');
    if (!nav) return;
    const anchor = nav.hidden ? $('#main') : nav;
    const topbar = $('.topbar');
    const inset = (topbar ? topbar.getBoundingClientRect().height : 0) + 12;
    // Keep the workflow above the selected detail instead of scrolling it away on focus.
    window.scrollTo({ top: Math.max(0, window.scrollY + anchor.getBoundingClientRect().top - inset), behavior: 'instant' });
  }

  function navigate() {
    closeSettings();
    syncRunControls();
    renderIdentity();
    renderFlowNav(true);
    renderStage(true);
    notifyView();
    dispatchRenderEvent();
    focusViewContext($('#stageBody'));
  }

  function selectRole(id) {
    state.view = { type: 'role', id };
    navigate();
  }

  function selectFinding(id, back) {
    state.view = { type: 'finding', id, back: back || null };
    navigate();
  }

  function selectCall(key, back) {
    state.view = { type: 'call', key, back: back || null };
    navigate();
  }

  function selectAcceptance() {
    state.view = { type: 'acceptance' };
    navigate();
  }

  function goOverview(focusNav) {

    state.view = { type: 'overview' };
    syncRunControls();
    renderIdentity();
    closeSettings();
    renderFlowNav(true);
    renderStage(true);
    notifyView();
    dispatchRenderEvent();
    focusViewContext($(focusNav ? '#flowNav' : '#stageBody'));
  }

  /* 返回目标：优先调用方带来的上下文 */
  function backTarget() {
    const v = state.view;
    if (!v) return null;
    if (v.back) return v.back;
    if (v.type === 'call') {
      const c = findCall(v.key);
      if (c && c.actor && c.actor !== 'host' && collab()) return { type: 'role', id: c.actor };
    }
    return null;
  }

  function backName(target) {
    if (!target) return null;
    if (target.type === 'guide') return '导览';
    if (target.type === 'role') return roleLabel(target.id) || '阶段';
    if (target.type === 'acceptance') return '宿主验收';
    if (target.type === 'call') return '调用记录';
    if (target.type === 'overview') return '流程总览';
    return null;
  }

  /* 返回条：返回上下文 + 流程总览 + 相邻阶段 */
  function stageNavBar(body, opts) {
    const bar = el('div', 'sv-bar');
    const navBtns = el('div', 'sv-bar-nav');
    const back = backTarget();
    if (back) {
      const b = el('button', 'back-btn');
      b.type = 'button';
      b.appendChild(icon('back'));
      b.appendChild(document.createTextNode('返回' + (backName(back) || '')));
      b.addEventListener('click', () => {
        state.view = { ...back };
        navigate();
      });
      navBtns.appendChild(b);
    }
    const ov = el('button', 'back-btn');
    ov.type = 'button';
    ov.appendChild(icon('back'));
    ov.appendChild(document.createTextNode('返回流程'));
    ov.addEventListener('click', () => goOverview(false));
    navBtns.appendChild(ov);
    bar.appendChild(navBtns);

    if (opts && opts.steps) {
      const idx = entryIndex(state.view);
      if (idx >= 0) {
        const entries = flowEntries();
        const prev = entries[idx - 1];
        const next = entries[idx + 1];
        const prevBtn = el('button', 'step-btn');
        prevBtn.type = 'button';
        prevBtn.appendChild(icon('back'));
        prevBtn.appendChild(document.createTextNode(prev ? '上一阶段 · ' + entryLabel(prev) : '上一阶段'));
        prevBtn.disabled = !prev;
        prevBtn.addEventListener('click', () => goEntry(prev));
        const nextBtn = el('button', 'step-btn');
        nextBtn.type = 'button';
        nextBtn.appendChild(document.createTextNode(next ? '下一阶段 · ' + entryLabel(next) : '已是最后阶段'));
        nextBtn.disabled = !next;
        nextBtn.addEventListener('click', () => goEntry(next));
        bar.appendChild(el('div', 'sv-bar-nav', null)).append(prevBtn, nextBtn);
      }
    }
    body.appendChild(bar);
  }

  function goEntry(e) {
    if (!e) return;
    if (e.kind === 'gate') selectAcceptance();
    else selectRole(e.id);
  }

  /* ---------- 渲染：主面板分发 ---------- */

  function viewSig() {
    const v = state.view || { type: 'overview' };
    const run = state.run || {};
    const r = report();
    let data;
    if (v.type === 'setup') data = [state.config, state.configError, currentCase(), currentMode(), state.creating];
    else if (v.type === 'role') {
      data = [roleRuns(v.id), buildCalls(run).calls.filter(c => c.actor === v.id),
        r && r.findings, r && r.changes, collab()];
    } else if (v.type === 'call') data = [findCall(v.key), findings()];
    else if (v.type === 'finding') data = [state.activeTab, findings().find(f => f.id === v.id)];
    else if (v.type === 'acceptance') data = [r && r.independent, r && r.verification, r && r.outcome];
    else data = [r, (run.events || []).length, latestCall(), currentCase()];
    // 比较真实内容而非 JSON 长度，等长状态/模型文本更新也不能遗漏。
    return JSON.stringify([v, run.id, run.status, run.error, data]);
  }

  function preserveFocus(root) {
    const active = document.activeElement;
    if (!active || !root.contains(active)) return () => {};
    const selector = 'button, a, summary, input, select, textarea, [role="tab"]';
    const key = n => n.id || [n.tagName, n.textContent, n.getAttribute('aria-label')].join('|');
    const oldKey = key(active);
    const index = Array.from(root.querySelectorAll(selector)).filter(n => key(n) === oldKey).indexOf(active);
    return () => {
      if (active.isConnected) return;
      const next = Array.from(root.querySelectorAll(selector)).filter(n => key(n) === oldKey)[Math.max(0, index)];
      (next || root).focus({ preventScroll: true });
    };
  }

  function renderStage(force) {
    for (const [id, record] of Object.entries(state.clauseRecords || {})) {
      if (state.view.type !== 'overview' || state.run?.id !== id) { record.drafts = {}; record.error = ''; }
    }
    const body = $('#stageBody');
    const sig = viewSig();
    if (!force && sig === state.stageSig) return;
    state.stageSig = sig;
    const v = state.view || { type: 'overview' };
    const restore = preserveFocus(body);
    try {
    if (v.type === 'prepare') { renderPreparation(body); return; }
    if (v.type === 'history') { renderProjectHistory(body); return; }
    if (v.type === 'adoption') { renderAdoption(body); return; }
    if (v.type === 'setup' && window.CG_JOURNEY_UI) { renderSetup(body); return; }
    if (v.type === 'role') {
      if (collab() || !report()) { renderRoleView(body, v.id); return; }
      // 无协作数据时角色视图不可用，回到总览
      state.view = { type: 'overview' };
    }
    if (v.type === 'finding') {
      const f = findings().find((x) => x.id === v.id);
      if (f) { renderFindingView(body, f); return; }
      state.view = { type: 'overview' };
    }
    if (v.type === 'call') {
      const c = findCall(v.key);
      if (c) { renderCallView(body, c); return; }
      state.view = { type: 'overview' };
    }
    if (v.type === 'acceptance') {
      renderAcceptanceView(body);
      return;
    }
    renderOverview(body);
    } finally { restore(); }
  }

  /* ---------- 仓库与依据入口，以及真实记录的独立讲解游标 ---------- */

  function runLabel() {
    const run = state.run;
    const known = run && state.config && (state.config.cases || []).find(c => c.id === run.case_id);
    return run && run.report && run.report.repository && run.report.repository.name || known && known.name || run && run.case_id || '最近一次运行';
  }

  // Current-session runs are separate from immutable historical reports.
  const pairedSamples = new Map();
  const testedAt = iso => new Date(iso).toLocaleString("zh-CN", { hour12: false });
  function evidenceTable(headings, data) {
    const table = el("table", "proof-table");
    const head = table.createTHead().insertRow();
    headings.forEach(title => head.appendChild(el("th", null, title)));
    const rows = table.createTBody();
    data.forEach(values => {
      const tr = rows.insertRow();
      values.forEach(value => {
        const cell = tr.insertCell();
        if (value instanceof Node) cell.appendChild(value); else cell.textContent = value;
      });
    });
    return table;
  }

  function coverageRows(rows) {
    const wrap = el("div", "proof-coverage");
    const open = rows.filter(row => row.missing.length || row.unresolved.length || row.status === "尚未审查" || row.status === "待补证");
    wrap.appendChild(el("h3", null, "条款覆盖 · " + rows.length + " 项"));
    if (open.length) wrap.appendChild(el("p", "proof-warn", open.length + " 项仍有证据缺口或待处理问题"));
    for (const row of rows) {
      const part = el("details", "proof-clause");
      const label = el("summary");
      label.append(el("span", null, row.title), el("strong", null, row.status));
      part.append(label);
      const refs = row.sources.map(s => s.file + ":" + s.line);
      if (refs.length) part.appendChild(el("p", "mono", refs.join(" · ")));
      if (row.findings.length) part.appendChild(el("p", null, "关联发现：" + row.findings.join("、")));
      if (row.unresolved.length) part.appendChild(el("p", "proof-warn", "仍待处置：" + row.unresolved.join("、")));
      row.missing.forEach(item => part.appendChild(el("p", "proof-warn", "需补充：" + item)));
      if (row.without_reproduction?.length && row.tests) part.appendChild(el("p","proof-warn","未找到对应的失败转通过记录：" + row.without_reproduction.join("、")));
      if (row.tests) part.appendChild(el("p", null, `关联文件中有 ${row.tests} 项新增测试，其中 ${row.reproduced} 项从失败变为通过。`));
      else part.appendChild(el("p", null, "该条款没有对应的双版测试结果。"));
      if (row.missing.length || row.unresolved.length) part.open = true;
      wrap.appendChild(part);
    }
    return wrap;
  }

  function pairedResults(pair, rows, at) {
    const result = el("div", "proof-results");
    const db = pair?.database;
    if (db) {
      const count = key => db.cases.filter(c => c[key + "_match"]).length;
      result.appendChild(el("h3", "proof-score", `数据库复测：原版 ${count("before")}/${db.cases.length}，修复版 ${count("after")}/${db.cases.length}`));
      const value = (set, ref) => {
        const row = set.find(r => r[0] === ref);
        return row ? "¥" + (row[3]/100).toLocaleString("zh-CN") : "已删除";
      };
      const balance = row => {
        const describe = side => {
          if (row.action === "new_post") return row[side].find(r=>r[0]==="D")?.[1] + " 号";
          if (row.action === "mixed") return ["B","D","E"].map(k=>value(row[side],k)).join(" / ");
          return value(row[side],row.action.startsWith("draft_")?"D":"B");
        };
        return [row.name,describe("before"),describe("after"),row.before_match ? (row.after_match?"两版一致":"出现回退") : (row.after_match?"已修复":"仍不符")];
      };
      const table=evidenceTable(["同一笔操作","原版读数","修复版读数","核对结果"],db.cases.map(balance));
      db.cases.forEach((row,i)=>{
        const line=table.tBodies[0].rows[i];
        if (!row.before_match && row.after_match) line.classList.add("changed");
        if (!row.after_match) line.lastElementChild.classList.add("proof-bad");
      });
      result.appendChild(table);
      result.appendChild(el("p", "proof-note", "逐行比对数据库。混合批次依次显示 2 号凭证、草稿和新订单。"));
      result.appendChild(el("p", "proof-note", "本次只测单一账簿和期间。日期、币种、汇率、科目和操作人未建模，仍需补证。"));
    }
    if (pair) {
      const details = el("details", "proof-tests");
      details.open = !db;
      const still = pair.total - pair.after_passed;
      const count = `新增测试：${pair.reproduced} 项由失败变为通过`;
      details.appendChild(el("summary", null, count + (still ? `，${still} 项仍失败` : `，修复版共通过 ${pair.after_passed}/${pair.total}`)));
      const verdict = value => value === "pass" ? "通过" : "失败";
      details.appendChild(evidenceTable(["新增用例", "原版", "修复版", "解释"], pair.tests.map(t =>
        [t.name, verdict(t.before), verdict(t.after), t.after !== "pass" ? "修复未通过" : t.before === "pass" ? "两版均通过" : "复现并修复"])));
      if (pair.tests.some(t=>t.before==="pass" && t.after==="pass")) details.appendChild(el("p", "proof-note", "两版都通过的测试可检查原有功能，但没有复现这次的缺陷。"));
      result.appendChild(details);
    }
    if (rows?.length) result.appendChild(coverageRows(rows));
    if (at) result.appendChild(el("p", "proof-note", "本机复测完成于 " + testedAt(at)));
    return result;
  }

  function samplePanel(id, sandbox, locked) {
    const box = el("section", "proof-sample");
    const item = pairedSamples.get(id) || {};
    const text = el("div");
    text.append(el("h3", null, "在本机验证修复"), el("p", "proof-note", sandbox ? "在断网副本中运行同一组测试，无需模型密钥。" : "需要 macOS 隔离环境。仍可查看已保存的审查记录。"));
    const button = el("button", "ov-action is-primary", item.busy ? "正在运行两版测试…" : item.result ? "再次复测" : "运行原版与修复版");
    button.type = "button"; button.id = "runPair"; button.disabled = locked || item.busy || !sandbox;
    button.addEventListener("click", async () => {
      pairedSamples.set(id,{busy:true});renderStage(true);
      try {
        const result = await fetchJSON("/api/cases/" + encodeURIComponent(id) + "/compare", {
          method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({confirmed:true})});
        pairedSamples.set(id,{result});
      } catch (error) { pairedSamples.set(id,{error:error.message}); }
      if (state.view.type==="setup" && currentCase()===id) {
        renderStage(true);document.querySelector(".proof-sample")?.scrollIntoView({block:"start"});
      }
    });
    const top=el("div","proof-head");top.append(text,button);box.appendChild(top);
    if (item.error) box.appendChild(el("p","prep-error",item.error));
    if (item.result) box.appendChild(pairedResults(item.result.paired,item.result.coverage,item.result.tested_at));
    return box;
  }

  function adoptionSummary(r) {
    const summary=el("div","proof-decision");
    const reg=r.verification?.final_regression;
    const rows=r.clause_coverage || [];
    const decisions=state.clauseRecords?.[state.run.id]?.record?.decisions || {};
    const pending=rows.filter(x=>!["accept_remediation","not_applicable","accept_observation"].includes(decisions[x.id]?.decision));
    const open=r.findings.filter(f=>!f.remediation?.applied);
    summary.appendChild(el("h3",null,"采纳前核对"));
    summary.appendChild(el("p",null,`${r.changes.length} 个文件将一起写入。${r.findings.length-open.length} 项发现已有修复，${open.length} 项仍待处理。`));
    summary.appendChild(el("p",null,reg?.status==="passed" ? "宿主已完成项目回归。" : "没有通过的运行记录，本轮依据为源码复核。"));
    if (reg?.paired) {
      summary.appendChild(el("p",null,`新增用例 ${reg.paired.after_passed}/${reg.paired.total} 通过，${reg.paired.reproduced} 项复现了原缺陷。测试随补丁保留，可用于后续版本。`));
    }
    if (pending.length) summary.appendChild(el("p","proof-warn","仍需人工确认：" + pending.map(x=>x.title).join("、")));
    for (const f of open) summary.appendChild(el("p","proof-warn",f.title));
    for (const item of rows) for (const gap of item.missing) summary.appendChild(el("p","proof-warn",item.title+"："+gap));
    rows.filter(r=>r.without_reproduction?.length).forEach(r=>summary.appendChild(el("p","proof-warn",r.title+"："+r.without_reproduction.join("、")+" 缺少失败转通过的测试证据。")));
    return summary;
  }

  function retainedChecks(a) {
    const box = el("div","proof-decision");
    const url = API.runs + "/" + encodeURIComponent(a.runId) + "/retained";
    const version = a.version;
    const btn = el("button","ov-action",a.testing?"正在检查…":version?"确认在隔离副本运行":"核对当前代码版本");
    btn.type="button";btn.disabled=a.working || a.testing;
    box.append(el("h3",null,"用已采纳的测试检查当前代码"));
    const refs=state.run?.report?.clause_coverage || [];
    refs.filter(r=>r.reproduced).forEach(r=>box.appendChild(el("p",null,r.title)));
    if (version) {
      box.append(el("p",null,`分支 ${version.branch} · ${Object.keys(version.files).length} 个快照文件 · ${version.runtime} · ${version.tests.join("、")}`));
      const scope = el("details","proof-tests");scope.append(el("summary",null,"核对这次要读取的文件"));
      Object.keys(version.files).forEach(n=>scope.appendChild(el("div","mono",n)));box.append(scope);
    }
    btn.onclick=async()=>{
      a.testing=true; a.error=""; renderStage(true);
      try {
        if (!version) a.version=await fetchJSON(url);
        else {
          a.data.last_check=await fetchJSON(url,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({digest:version.digest,confirmed:true})});
          a.version=null;
        }
      } catch(e){a.version=null;a.error=e.message;}
      finally {a.testing=false;renderStage(true);}
    };
    box.appendChild(btn);
    const last=a.data.last_check;
    if (last) {
      box.appendChild(el("p",last.passed===last.total?"proof-score":"proof-warn",`上次复测 ${last.passed}/${last.total} 通过 · ${testedAt(last.tested_at)}`));
      last.tests.filter(t=>t.current!=="pass").forEach(t=>box.appendChild(el("p","proof-warn",t.name+" 未通过，请核对相应修改。")));
    }
    return box;
  }

  function openSetup() {
    state.view = { type: 'setup' };
    navigate();
    loadConfig();
  }

  function renderSetup(body) {
    const cfg = state.config;
    const selected = cfg && (cfg.cases || []).find(c => c.id === currentCase());
    const locked = state.initializing || busy() || state.creating;
    const mode = currentMode();
    const replayAvailable = !!(selected && selected.replay_available);
    const run = state.run;
    const cases = cfg ? visibleCases(cfg).map(c => {
      const std = c.standard || {};
      const clauseList = (std.document && Array.isArray(std.document.requirements) && std.document.requirements.length)
        ? std.document.requirements
        : [...(std.requirements || []), ...(std.review_requirements || [])];
      const stdParts = [std.name, std.version].filter(Boolean);
      return {
        id: c.id, name: c.name, description: c.description || '',
        standardBadge: stdParts.length ? stdParts.join(' · ') : '',
        clauseCount: clauseList.length,
        task: c.standard && c.standard.review_requirements || c.prepared ? '对照所选源码与版本化条款查找不符合项，独立复核修改；配置了项目测试时执行验证，最后由你审阅和采纳。' : c.task || '',
        replayAvailable: !!c.replay_available, recordedFindings: c.recorded_findings, recordedFindingTitle: c.recorded_finding_title,
        sourceLabel: c.repository && (c.repository.url || c.repository.name) || '本地内容快照',
      };
    }) : [];
    window.CG_JOURNEY_UI.render(body, {
      screen: 'setup', loading: !cfg && !state.configError, error: state.configError,
      locked, creating: state.creating, caseId: currentCase(), mode, cases,
      standard: selected && selected.standard || cfg && cfg.standard || {},
      pairedPanel: selected?.paired_available ? samplePanel(currentCase(), cfg.sandbox?.available, locked) : null,
      recoveryNotices: cfg && cfg.input_notices || [],
      modes: [
        { id: 'replay', label: '已保存真实运行', available: replayAvailable, note: selected && selected.standard ? '免模型密钥，直接加载该仓库的真实运行记录、补丁差异与独立验证证据。' : '回放该仓库的原始记录，进入可暂停的讲解导览。' },
        { id: 'live', label: '实时调用模型', available: !!(cfg && cfg.live_available && (!selected || selected.input_available !== false)), note: selected && selected.input_available === false ? '输入快照不可用，请重新准备；已有记录仍可回放。' : cfg && cfg.live_available ? '在独立隔离副本中启动新一轮四角色实时审查，会调用已配置的模型服务。' : cfg && cfg.live_disabled_reason || '模型服务尚不可用。' },
      ],
      savedRun: run ? { label: runLabel(), mode: run.mode, status: label(runStatusLabel, run.status) } : null,
      canStart: !!cfg && !!mode && !locked && (mode === 'replay' || !(selected && (selected.confirmed === false || selected.input_available === false))),
      startLabel: state.creating ? '正在创建任务…' : busy() ? '任务正在运行' : !mode ? '先选择运行方式' : mode === 'live' ? '开始实时审查' : selected && selected.standard ? '打开真实运行回放' : '开始回放导览',
      startNote: '仅审查确认快照中的源码与选定版本条款；修改在隔离副本完成，原仓库须经人工确认后写入。',
    }, {
      onCaseChange(id) {
        if (locked || !cases.some(c => c.id === id)) return;
        $('#caseSelect').value = id;
        const pending = (cfg.cases || []).find(c => c.id === id);
        if (pending && pending.prepared && pending.confirmed === false) { openPreparation(id); return; }
        syncRunControls();
        renderIdentity();
        renderEnv(cfg);
        renderStage(true);
      },
      onModeChange(id) {
        if (locked || !['live', 'replay'].includes(id)) return;
        const input = id === 'live' ? $('#modeLive') : $('#modeReplay');
        if (!input || input.disabled) return;
        input.checked = true;
        syncRunControls();
        renderIdentity();
        renderStage(true);
      },
      onPrepare: id => openPreparation(id),
      onStart: startRun,
      onOpenSaved: () => goOverview(),
      onShowWorkbench: () => goOverview(),
      onSettings: openSettings,
    });
  }

  async function openProjectHistory(projectId = '') {
    state.history = {projectId,loading:true,rows:[],error:''}; state.view={type:'history'};navigate();
    try{state.history.rows=await fetchJSON('/api/runs?limit=100'+(projectId?'&project_id='+encodeURIComponent(projectId):''));}
    catch(e){state.history.error=e.message;}finally{state.history.loading=false;renderStage(true);}
  }

  async function openHistoricalRun(id) {
    try {
      stopPolling();
      state.run = await fetchJSON(API.runs + '/' + encodeURIComponent(id));
      state.view = { type: 'overview' };
      state.stageSig = '';
      resetTick();
      navigate();
      syncRunControls();
      if (state.run && (state.run.status === 'queued' || state.run.status === 'running')) {
        startPolling();
      }
    } catch (e) {
      state.history.error = e.message;
      renderStage(true);
    }
  }

  function setPreparationValues(p, options) {
    ['name','repository_url','legal_preset','source_url','clause_text','scenario','profile','project_test','project_test_command','page_paths','source_paths','files','rule_ids'].forEach(key=>{if(options[key]!==undefined)p[key]=options[key];});
    if(options.project_test)p.project_test_command=[options.project_test.runtime,...options.project_test.arguments].map(arg=>JSON.stringify(arg)).join(' ');
    if(options.requirements_document){const doc=options.requirements_document;p.document_title=doc.title;p.document_version=doc.version;p.document_url=doc.source_url||'';p.document_text=doc.text;}
  }

  async function configureProject(id) {
    await openPreparation();const p=state.preparation;p.working=true;renderStage(true);
    try{const project=await fetchJSON('/api/projects/'+encodeURIComponent(id));const options=project.configuration;p.project_id=id;p.path=project.root;setPreparationValues(p,options);}catch(e){p.error=e.message;}finally{p.working=false;renderStage(true);}
  }

  async function refreshProject(id) {
    await openPreparation();const p=state.preparation;p.working=true;renderStage(true);
    try{p.preview=await fetchJSON('/api/projects/'+encodeURIComponent(id)+'/refresh',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});}
    catch(e){p.error=e.message;}finally{p.working=false;renderStage(true);}
  }

  function renderProjectHistory(body) {
    body.replaceChildren();
    const h = state.history;
    const panel = el('div', 'panel');
    body.appendChild(panel);

    const head = el('div', 'pn-head');
    const title = el('div', 'pn-title');
    title.appendChild(el('h2', 'pn-h', '项目审查历史'));
    title.appendChild(el('p', 'pn-sub', '按项目检索历次真实审查与回放记录，或重新读取当前代码建立新一轮对比。'));
    head.appendChild(title);
    const back = el('button', 'btn-ghost', '返回仓库选择');
    back.type = 'button';
    back.addEventListener('click', openSetup);
    head.appendChild(back);
    panel.appendChild(head);

    const bar = el('div', 'history-bar');
    const filterWrap = el('div', 'history-filter');
    const labelEl = el('label', null, '筛选项目');
    labelEl.htmlFor = 'historyProject';
    const select = el('select', 'case-select');
    select.id = 'historyProject';
    [{ id: '', name: '所有项目' }, ...((state.config && state.config.projects) || [])].forEach(p => {
      const option = el('option', null, p.name);
      option.value = p.id;
      select.appendChild(option);
    });
    select.value = h.projectId;
    select.addEventListener('change', () => openProjectHistory(select.value));
    filterWrap.append(labelEl, select);
    bar.appendChild(filterWrap);

    if (h.projectId) {
      const again = el('button', 'btn-run', '读取当前代码并重新检查');
      again.type = 'button';
      again.disabled = busy();
      again.addEventListener('click', () => refreshProject(h.projectId));
      const change = el('button', 'ov-action', '更改条款与检查配置');
      change.type = 'button';
      change.disabled = busy();
      change.addEventListener('click', () => configureProject(h.projectId));
      bar.append(again, change);
    }
    panel.appendChild(bar);

    if (h.error) { const error = el('p', 'prep-error', h.error); error.setAttribute('role', 'alert'); panel.appendChild(error); }
    if (h.loading) { panel.appendChild(el('p', 'empty', '正在读取历史记录…')); return; }
    if (!h.rows.length) { panel.appendChild(el('p', 'empty', '该项目还没有审查记录。')); return; }

    const scroll = el('div', 'table-scroll');
    const table = el('table', 'prep-targets');
    const thead = el('thead');
    const headRow = el('tr');
    ['项目', '时间', '结果', '方式', '操作'].forEach(name => headRow.appendChild(el('th', null, name)));
    thead.appendChild(headRow);
    table.appendChild(thead);
    const tbody = el('tbody');
    h.rows.forEach(run => {
      const row = el('tr');
      [run.name, run.created_at ? new Date(run.created_at).toLocaleString() : '时间未记录', outcomeLabel[run.outcome] || run.status, run.mode === 'replay' ? '真实记录回放' : '实时审查'].forEach(text => row.appendChild(el('td', null, text)));
      const cell = el('td');
      const open = el('button', 'ov-action', '打开结果');
      open.type = 'button';
      open.addEventListener('click', () => openHistoricalRun(run.id));
      cell.appendChild(open);
      row.appendChild(cell);
      tbody.appendChild(row);
    });
    table.appendChild(tbody);
    scroll.appendChild(table);
    panel.appendChild(scroll);
  }

  async function openAdoption() {
    const id=state.run.id;state.adoption={runId:id,loading:true,working:false,checked:false,selected:[],data:null,error:''};state.view={type:'adoption'};navigate();
    try{state.adoption.data=await fetchJSON(API.runs+'/'+encodeURIComponent(id)+'/adoption');}catch(e){state.adoption.error=e.message;}finally{state.adoption.loading=false;renderStage(true);}
  }

  async function submitAdoption(action='apply') {
    const a=state.adoption;if(a.working||!a.checked)return;a.working=true;a.error='';renderStage(true);
    try{const record=await fetchJSON(API.runs+'/'+encodeURIComponent(a.runId)+'/adoption'+(action==='apply'?'':'/'+action),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({confirmed:true,digest:a.data.recovery?.digest||a.data.digest,files:a.selected})});a.data={record};a.checked=false;if(record.status==='recovery_required')a.data=await fetchJSON(API.runs+'/'+encodeURIComponent(a.runId)+'/adoption');}
    catch(e){a.error=e.message;}finally{a.working=false;renderStage(true);}
  }

  function renderAdoption(body) {
    body.replaceChildren();
    const a = state.adoption;
    const panel = el('div', 'panel');
    body.appendChild(panel);

    const head = el('div', 'pn-head');
    const title = el('div', 'pn-title');
    title.appendChild(el('h2', 'pn-h', '审阅并采纳补丁'));
    title.appendChild(el('p', 'pn-sub', '逐项核对已批准的完整变更，核验原仓库版本后写入，并保留受保护的回退备份。'));
    head.appendChild(title);
    const back = el('button', 'btn-ghost', '返回审查结果');
    back.type = 'button';
    back.addEventListener('click', () => goOverview());
    head.appendChild(back);
    panel.appendChild(head);

    if (a.error) { const error = el('p', 'prep-error', a.error); error.setAttribute('role', 'alert'); panel.appendChild(error); }
    if (a.loading) { panel.appendChild(el('p', 'empty', '正在核对原仓库版本与修改文件…')); return; }
    if (!a.data) return;

    if (a.data.recovery) {
      const recovery = a.data.recovery;
      panel.appendChild(el('p', 'body-text', '上次采纳或回退未完成。可以把未发生后续编辑的文件恢复到采纳前。'));
      const files = el('ul', 'plain-list');
      recovery.files.forEach(file => files.appendChild(el('li', null, file.file + ' · ' + ({ before: '已是采纳前版本', after: '可恢复', conflict: '有后续编辑，保持不动', backup_error: '备份不可用' }[file.state] || file.state) + (file.detail ? '：' + file.detail : ''))));
      panel.appendChild(files);
      const agreement = el('label', 'prep-confirm');
      const check = el('input');
      check.type = 'checkbox';
      check.checked = a.checked;
      check.disabled = a.working;
      check.addEventListener('change', () => { a.checked = check.checked; renderStage(true); });
      agreement.append(check, document.createTextNode('我确认将未冲突文件恢复到采纳前，保留后续编辑。'));
      const restore = el('button', 'btn-run', a.working ? '正在恢复…' : '恢复未冲突文件');
      restore.type = 'button';
      restore.disabled = a.working || !a.checked || !recovery.can_restore;
      restore.addEventListener('click', () => submitAdoption('recover'));
      panel.append(agreement, restore);
      return;
    }

    if (a.data.record) {
      const record = a.data.record;
      panel.appendChild(el('p', 'ov-compare-bar', ({ applied: '补丁已应用到原仓库，尚未提交 Git。', reverted: '本次应用已回退。', rolled_back: '应用失败后已恢复原文件。', recovery_required: '文件发生并发修改，请按备份逐项恢复。' })[record.status] || record.status));
      const files = el('div', 'filelist');
      record.files.forEach(f => files.appendChild(el('code', null, f.file)));
      panel.appendChild(files);
      if (record.status !== 'applied') return;
      if (state.run?.report?.verification?.final_regression?.paired?.reproduced) panel.appendChild(retainedChecks(a));
    } else {
      panel.appendChild(adoptionSummary(state.run.report));
      panel.appendChild(el('p', 'body-text', '原仓库版本已匹配。独立审查绑定完整补丁，请逐项核对全部修改；应用前会再次核对源码版本。'));
      a.data.changes.forEach(change => {
        const sec = el('div', 'prep-section');
        const labelEl = el('label', 'prep-confirm');
        const check = el('input');
        check.type = 'checkbox';
        check.checked = a.selected.includes(change.file);
        check.disabled = a.working;
        check.addEventListener('change', () => {
          a.selected = check.checked ? [...a.selected, change.file] : a.selected.filter(n => n !== change.file);
          renderStage(true);
        });
        labelEl.append(check, el('span', 'mono', change.file));
        const detail = el('details', 'prep-details');
        detail.append(el('summary', null, '查看完整补丁差异 · ' + change.file));
        detail.appendChild(patchSection(null, change.patch));
        sec.append(labelEl, detail);
        panel.appendChild(sec);
      });
    }

    const revert = Boolean(a.data.record);
    const agreement = el('label', 'prep-confirm');
    const checkbox = el('input');
    checkbox.type = 'checkbox';
    checkbox.checked = a.checked;
    checkbox.disabled = a.working;
    checkbox.addEventListener('change', () => { a.checked = checkbox.checked; renderStage(true); });
    agreement.append(checkbox, document.createTextNode(revert ? '我确认回退本次应用；有后续修改的文件将受到保护。' : '我已核对完整补丁，确认将全部修改写入原仓库。'));
    const submit = el('button', 'btn-run', a.working ? '正在处理…' : revert ? '回退本次应用' : '应用选定文件');
    submit.type = 'button';
    submit.disabled = a.working || !a.checked || (!revert && a.selected.length !== a.data.changes.length);
    submit.addEventListener('click', () => submitAdoption(revert ? 'revert' : 'apply'));
    panel.append(agreement, submit);
  }

  function renderImportedClauses(r) {
    const documentInfo = r.standard?.document;
    if (!documentInfo) return null;
    const box = el('section', 'clause-review');

    const id = state.run.id;
    state.clauseRecords = state.clauseRecords || {};
    let cached = state.clauseRecords[id];
    if (!cached) {
      cached = state.clauseRecords[id] = { loading: true, record: { decisions: {} }, error: '' };
      fetchJSON(API.runs + '/' + encodeURIComponent(id) + '/clauses').then(record => { cached.record = record; }).catch(e => { cached.error = e.message; }).finally(() => {
        cached.loading = false;
        if (state.view.type === 'overview' && state.run.id === id) renderStage(true);
      });
    }
    cached.drafts = cached.drafts || {};
    const unresolved = item => !['accept_observation', 'accept_remediation', 'not_applicable'].includes(cached.record.decisions[item.id]?.decision);
    const totalCount = documentInfo.requirements.length;
    const pending = documentInfo.requirements.filter(unresolved).length;
    const currentFilter = cached.filter || 'pending';

    const headBar = el('div', 'clause-head-bar');
    const headTitle = el('div', 'clause-head-title');
    headTitle.appendChild(el('h3', null, '用户条款复核'));
    headTitle.appendChild(el('p', null, documentInfo.title + ' · ' + documentInfo.version + ' · 待处理 ' + pending + ' 项，已处理 ' + (totalCount - pending) + ' 项'));
    headBar.appendChild(headTitle);

    const seg = el('div', 'seg-control');
    seg.setAttribute('role', 'group');
    seg.setAttribute('aria-label', '筛选显示条款');
    [['pending', '待处理 (' + pending + ')'], ['all', '全部条款 (' + totalCount + ')']].forEach(([value, text]) => {
      const btn = el('button', 'seg-btn', text);
      btn.type = 'button';
      btn.setAttribute('aria-pressed', currentFilter === value ? 'true' : 'false');
      btn.addEventListener('click', () => { cached.filter = value; renderStage(true); });
      seg.appendChild(btn);
    });
    headBar.appendChild(seg);
    box.appendChild(headBar);

    if (cached.error) box.appendChild(el('p', 'prep-error', cached.error));

    const toolbar = el('div', 'clause-toolbar');
    if (state.run.status === 'completed' && state.run.mode === 'live' && r.input_profile === 'source-review'
      && Object.values(cached.record.decisions).some(item => item.decision === 'request_changes')) {
      const revise = el('button', 'ov-action is-primary', '按复核意见继续整改');
      revise.type = 'button';
      revise.disabled = state.creating;
      revise.addEventListener('click', () => startRun(id));
      toolbar.appendChild(revise);
    }
    if (Object.keys(cached.record.decisions).length) {
      const linkEl = el('a', 'ov-action', '下载含人工复核的报告');
      linkEl.href = API.runs + '/' + encodeURIComponent(id) + '/reviewed/report.html';
      linkEl.target = '_blank';
      linkEl.rel = 'noopener';
      toolbar.appendChild(linkEl);
    }
    if (toolbar.childElementCount) box.appendChild(toolbar);

    const visibleReqs = documentInfo.requirements.filter(item => currentFilter === 'all' || unresolved(item));
    if (!visibleReqs.length) {
      box.appendChild(el('p', 'empty', '所有条款均已记录人工处理意见。可切换至“全部条款”查看记录。'));
      return box;
    }

    visibleReqs.forEach(requirement => {
      const evidence = (r.clause_assessments || []).find(item => item.requirement_id === requirement.id);
      const prior = cached.record.decisions[requirement.id];
      const draft = cached.drafts[requirement.id];
      const detail = el('details', 'clause-item');
      detail.open = !!draft;

      const summary = el('summary');
      const left = el('span', null, requirement.id + ' · ' + requirement.title);
      const statusText = prior
        ? ({ needs_evidence: '待补证', request_changes: '待整改', accept_observation: '已认可观察', accept_remediation: '已认可整改', not_applicable: '不适用' }[prior.decision] || prior.decision)
        : !evidence ? '审查未完成' : evidence.missing_evidence.length ? '待补证' : '待确认';
      const statusVariant = prior && ['accept_observation', 'accept_remediation', 'not_applicable'].includes(prior.decision) ? 'ok' : prior && prior.decision === 'request_changes' ? 'bad' : 'warn';
      summary.append(left, chip(statusText, statusVariant));
      detail.appendChild(summary);

      const bodyWrap = el('div', 'clause-body');
      bodyWrap.appendChild(el('pre', 'source-preview', requirement.text));
      if (evidence) {
        bodyWrap.appendChild(el('p', 'body-text', evidence.summary));
        evidence.sources.forEach(source => {
          const fig = el('figure', 'finding-source');
          const cap = el('figcaption', 'source-caption');
          cap.append(icon('code'), el('span', 'mono', source.file + ':' + source.line_start + '–' + source.line_end));
          fig.append(cap, el('pre', 'source-preview', source.snippet));
          bodyWrap.appendChild(fig);
        });
        evidence.missing_evidence.forEach(item => bodyWrap.appendChild(el('p', 'ov-compare-bar', '待补资料：' + item)));
      } else {
        bodyWrap.appendChild(el('p', 'empty', '本次尚未形成该条款的完整源码审查意见。'));
      }

      const form = el('div', 'clause-form');
      const labelEl = el('label', null, '人工处理意见');
      const select = el('select', 'case-select');
      select.id = 'clause-' + requirement.id;
      labelEl.htmlFor = select.id;
      [['needs_evidence', '仍需补充证据'], ['accept_observation', '认可当前源码观察'], ['accept_remediation', '认可本次源码整改'], ['request_changes', '要求继续整改'], ['not_applicable', '本项目不适用']].forEach(([value, text]) => {
        const option = el('option', null, text);
        option.value = value;
        select.appendChild(option);
      });
      select.value = draft?.decision || prior?.decision || 'needs_evidence';

      const reasonLabel = el('label', null, '复核理由');
      const reason = el('textarea', 'case-select');
      reason.rows = 3;
      reason.id = 'clause-reason-' + requirement.id;
      reasonLabel.htmlFor = reason.id;
      reason.value = draft?.reason ?? prior?.reason ?? '';
      const keepDraft = () => { cached.drafts[requirement.id] = { decision: select.value, reason: reason.value }; };
      select.addEventListener('change', keepDraft);
      reason.addEventListener('input', keepDraft);
      select.disabled = reason.disabled = !!cached.saving;

      const save = el('button', 'ov-action', cached.saving === requirement.id ? '正在保存…' : '保存人工复核意见');
      save.type = 'button';
      save.disabled = cached.loading || busy() || cached.saving || state.run.mode === 'replay';
      save.addEventListener('click', async () => {
        if (cached.saving) return;
        keepDraft();
        cached.saving = requirement.id;
        save.disabled = select.disabled = reason.disabled = true;
        renderStage(true);
        try {
          cached.record = await fetchJSON(API.runs + '/' + encodeURIComponent(id) + '/clauses/' + requirement.id, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ confirmed: true, document_sha256: documentInfo.sha256, decision: select.value, reason: reason.value })
          });
          delete cached.drafts[requirement.id];
          cached.error = '';
        } catch (e) { cached.error = e.message; }
        finally { cached.saving = false; if (state.run?.id === id && state.view.type === 'overview') renderStage(true); }
      });

      form.append(labelEl, select, reasonLabel, reason, save);
      bodyWrap.appendChild(form);
      detail.appendChild(bodyWrap);
      box.appendChild(detail);
    });
    return box;
  }

  async function openPreparation(id) {
    if (busy() || state.creating) return;
    state.preparation = { source_type: 'repository', path: '', source_paths:'', page_paths:'', profile: 'source-review', project_test_command: '', document_title: '', document_version: '', document_url: '', document_text: '', rule_ids: (state.config?.default_rules || []).filter(id => (state.config?.rule_catalog?.rules || []).some(r => r.id === id)), files: [], name: '', repository_url: '', legal_preset: 'none', source_url: '', clause_text: '', scenario: '', preview: null, checked: false, working: false, error: '' };
    state.view = { type: 'prepare' };
    if (id) {
      try { state.preparation.preview = await fetchJSON('/api/inputs/' + encodeURIComponent(id)); }
      catch (e) { state.preparation.error = e.message; }
    }
    navigate();
  }

  async function selectPreparationFiles(list) {
    const p = state.preparation;
    const files = Array.from(list || []).filter(file => {
      const path = file.webkitRelativePath || file.name;
      return /[.]html?$/i.test(path) && !path.split('/').some(part => part.startsWith('.'));
    });
    p.error = '';
    if (!files.length || files.length > 16 || files.some(f => f.size > 128 * 1024) || files.reduce((n, f) => n + f.size, 0) > 2 * 1024 * 1024) {
      p.error = '请选择 1 至 16 个 HTML 文件，单个最多 128 KiB，总量最多 2 MiB。';
      renderStage(true); return;
    }
    try {
      p.files = await Promise.all(files.map(async file => ({
        path: file.webkitRelativePath ? file.webkitRelativePath.split('/').slice(1).join('/') : file.name,
        content: new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()),
      })));
      if (!p.name) p.name = files[0].webkitRelativePath ? files[0].webkitRelativePath.split('/')[0] : files[0].name.replace(/[.]html?$/i, '');
    } catch (e) { p.files = []; p.error = '无法读取 UTF-8 HTML 文件：' + e.message; }
    renderStage(true);
  }

  function documentPicker(p) {
    const block = el('div', 'prep-import');
    const label = el('label', 'set-h', '上传法规或内部规则');
    const file = el('input'); file.id = 'prepDocument'; file.type = 'file';
    file.accept = '.pdf,.md,.txt'; file.disabled = p.working; label.htmlFor = file.id;
    const hint = el('span', 'run-hint', '文本型 PDF、Markdown 或 TXT，最多 8 MiB。文件在本机读取，只提交你确认的正文。');
    const status = el('p', 'run-hint'); status.setAttribute('role', 'status');
    const fields = el('div', 'prep-import-row');
    const selection = el('select', 'case-select'); selection.id = 'prepExcerpt';
    selection.setAttribute('aria-label', '选择原文范围');
    const apply = el('button', 'btn-ghost', '采用选中原文'); apply.type = 'button'; apply.id = 'prepUseExcerpt';
    const preview = el('pre', 'prep-excerpt'); preview.id = 'prepExtract'; preview.tabIndex = 0;
    preview.setAttribute('aria-label', '文件原文预览');
    const item = el('select', 'case-select'); item.id = 'prepItem'; item.hidden = true;
    item.setAttribute('aria-label', '选择条内分项');
    fields.append(selection, item, apply); fields.hidden = preview.hidden = true;
    block.append(label, file, hint, status, fields, preview);
    file.addEventListener('change', async () => {
      const source = file.files[0];
      if (!source) return;
      fields.hidden = preview.hidden = true;
      status.textContent = '正在本机读取…'; file.disabled = true;
      try {
        if (!source.size || source.size > 8 * 1024 * 1024) throw new Error('请选择非空、最多 8 MiB 的文档。');
        const pdf = /[.]pdf$/i.test(source.name);
        if (!pdf && !/[.](md|txt)$/i.test(source.name)) throw new Error('请选择 PDF、Markdown 或 TXT 文件。');
        const pages = pdf ? (await fetchJSON('/api/documents/pdf', {method:'POST', body:source})).pages
          : [new TextDecoder('utf-8', {fatal:true}).decode(await source.arrayBuffer())];
        const numbered = pdf && pages.length > 1 && pages.every((s, i) => {
          const header = s.split('\n', 1)[0].trim().normalize('NFKC');
          return header === String(i + 1);
        });
        const text = pages.map(s => numbered ? s.slice(s.indexOf('\n') + 1) : s).join('\n');
        if (!text.trim() || text.includes('\0')) throw new Error('文档没有可用的文字，请检查文本编码。');
        const ranges = [{label:'整份文档', start:0, end:text.length}];
        const offsets = [0];
        if (pdf) pages.forEach((page, i) => {
          const start = offsets[i];
          const end = start + page.length - (numbered ? page.indexOf('\n') + 1 : 0);
          ranges.push({label:`第 ${i+1} 页`, start, end}); offsets.push(end + 1);
        });
        const articles = [...text.matchAll(/^[ \t　]*(Article[ \t]+\d+[a-z]?[ \t]*$|第[零〇一二三四五六七八九十百千两0-9]+条(?=[ \t　]|$))/gmi)];
        const labelAt = (name, start) => pdf ? name + ' · 第 ' + offsets.findIndex(v => v > start) + ' 页' : name;
        for (const [i, hit] of articles.entries()) {
          const start = hit.index, end = articles[i+1]?.index ?? text.length;
          const name = hit[1].trim();
          ranges.push({label:labelAt(name, start), name, start, end});
        }
        selection.replaceChildren();
        ranges.forEach((r, i) => selection.add(new Option(r.label, String(i))));
        let parts = [];
        const current = () => parts[item.selectedIndex];
        const readRange = () => text.slice(current().start, current().end);
        const showText = () => {
          preview.hidden = false; preview.textContent = readRange(); preview.scrollTop = 0;
          apply.disabled = !preview.textContent.trim();
          apply.textContent = p.document_text ? '替换下方正文' : '采用选中原文';
        };
        selection.onchange = () => {
          const section = ranges[selection.selectedIndex];
          parts = [section]; item.replaceChildren(new Option('整条原文', ''));
          if (section.name?.startsWith('第')) {
            const rows = [...text.slice(section.start, section.end).matchAll(/^[ \t　]*[（(]([一二三四五六七八九十百]+)[）)]/gm)];
            for (const [i, hit] of rows.entries()) {
              const start = section.start + hit.index;
              const end = rows[i+1] ? section.start + rows[i+1].index : section.end;
              const name = section.name + '第（' + hit[1] + '）项';
              const label = labelAt(name, start);
              parts.push({name, label, start, end}); item.add(new Option(label, String(i+1)));
            }
          }
          item.hidden = parts.length === 1; showText();
        };
        item.onchange = showText;
        apply.onclick = () => {
          const part = current();
          const raw = readRange().replace(/[\u0002\u00ad](?=[A-Za-z])/g, '').trim();
          const content = part.name ? '# ' + part.label + '\n' + raw : raw;
          if (new TextEncoder().encode(content).length > 32000) {
            status.textContent = '正文超过 32,000 字节，请缩小范围，或从预览复制需审查的段落。'; return;
          }
          if (p.document_text && p.importedFile !== source) {
            for (const field of ['document_title', 'document_version', 'document_url']) {
              p[field] = ''; document.getElementById('prep-' + field).value = '';
            }
          }
          p.importedFile = source;
          p.document_text = content;
          if (!p.document_title) p.document_title = source.name.replace(/[.][^.]+$/, '');
          document.getElementById('prep-document_text').value = content;
          document.getElementById('prep-document_title').value = p.document_title;
          status.textContent = '已载入 ' + part.label + '。请核对名称、版本、原文与来源。';
          preview.hidden = true; apply.textContent = '替换下方正文';
          document.getElementById('prep-document_text').focus();
        };
        status.textContent = (pdf ? `${pages.length} 页 · ` : '') + (articles.length ? `识别到 ${articles.length} 个条号。` : '') + '选择本次要核对的范围。';
        selection.onchange(); fields.hidden = preview.hidden = false;
      } catch (error) {
        status.textContent = error instanceof TypeError ? '文件无法读取，请检查网络或使用 UTF-8 编码。' : error.message;
      } finally { file.disabled = false; }
    });
    return block;
  }

  async function submitPreparation() {
    const p = state.preparation; if (p.working) return;
    p.working = true; p.error = ''; renderStage(true);
    try {
      const payload = {files:p.files,name:p.name,repository_url:p.repository_url,legal_preset:p.legal_preset,source_url:p.source_url,clause_text:p.clause_text,scenario:p.scenario,profile:p.profile};
      if (p.profile === 'web-accessibility') payload.rule_ids = p.rule_ids;
      if (p.document_text.trim()) payload.requirements_document = {title:p.document_title,version:p.document_version,source_url:p.document_url,text:p.document_text};
      if (p.source_type === 'repository') { delete payload.files; payload.path = p.path; payload.project_test_command = p.project_test_command; payload.page_paths=p.page_paths||'';payload.source_paths=p.source_paths||'';if(!p.document_text.trim())payload.requirements_document=null; }
      if (p.source_type === 'files') payload.project_test = p.project_test;
      p.preview = await fetchJSON(p.source_type === 'repository' ? (p.project_id?'/api/projects/'+encodeURIComponent(p.project_id)+'/refresh':'/api/projects') : '/api/inputs/prepare', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});

      if (p.preview.project) p.project_id = p.preview.project.id;
      p.checked = false;
    } catch (e) { p.error = e.message; }
    finally { p.working = false; renderIdentity(); renderStage(true); }
  }

  async function confirmPreparation() {
    const p = state.preparation; if (!p.checked || p.working || !p.preview) return;
    p.working = true; p.error = ''; renderStage(true);
    try {
      const ready = await fetchJSON('/api/inputs/' + encodeURIComponent(p.preview.id) + '/confirm', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ digest: p.preview.digest, confirmed: true }) });
      await loadConfig(); $('#caseSelect').value = ready.id;
      state.preparation = null; state.view = { type: 'setup' }; navigate();
    } catch (e) { p.error = e.message; p.working = false; renderStage(true); }
  }

  function renderPreparation(body) {
    body.replaceChildren();
    const p = state.preparation;
    const panel = el('div', 'panel');
    body.appendChild(panel);

    const head = el('div', 'pn-head');
    const title = el('div', 'pn-title');
    title.appendChild(el('h2', 'pn-h', p.preview ? '确认本次检查范围' : '接入代码仓库与法规文档'));
    title.appendChild(el('p', 'pn-sub', p.preview ? '核对文件清单、版本摘要与条款正文，明确确认后方可纳入实时审查。' : '选择源码范围，上传或粘贴法规、技术标准或企业内部规则。'));
    head.appendChild(title);
    const side = el('div', 'pn-side');
    const back = el('button', 'btn-ghost', '返回仓库选择');
    back.type = 'button';
    back.addEventListener('click', () => { state.preparation = null; openSetup(); });
    side.appendChild(back);
    head.appendChild(side);
    panel.appendChild(head);

    if (p.error) { const error = el('p', 'prep-error', p.error); error.setAttribute('role', 'alert'); panel.appendChild(error); }
    if (p.preview) {
      const view = p.preview; const plan = view.assessment_plan || {};
      const edit = el('button', 'ov-action', '返回编辑条款与范围');
      edit.type = 'button'; edit.disabled = p.working;
      edit.addEventListener('click', async () => {
        if (!p.path && !p.files.length) {
          const projectId = view.project?.id || view.repository?.project_id;
          if (projectId) { await configureProject(projectId); return; }
          p.working = true;
          try { setPreparationValues(p, await fetchJSON('/api/inputs/' + encodeURIComponent(view.id) + '/edit')); p.source_type = 'files'; }
          catch (e) { p.error = e.message; return; }
          finally { p.working = false; renderStage(true); }
        }
        p.preview = null; p.checked = false; p.error = ''; renderStage(true);
      });
      side.prepend(edit);

      const secInfo = el('section', 'prep-section');
      secInfo.appendChild(el('p', 'ov-compare-bar', view.name + ' · ' + view.files.length + ' 个文件 · 内容版本 ' + String(view.version).slice(0, 24)));
      secInfo.appendChild(el('h3', null, view.profile === 'source-review' ? '本次源码审查' : '本次自动核对'));
      if (view.profile === 'source-review') secInfo.appendChild(el('p', 'body-text', '静态追踪条款与实现，不启动服务或浏览器。' + (view.project_test ? '按确认的命令额外执行项目测试。' : '本轮不执行项目代码。')));
      const auto = el('details', 'prep-details');
      auto.appendChild(el('summary', null, '查看已选择的 ' + (plan.automatic || []).length + ' 项规则'));
      const rulesList = el('ul', 'plain-list');
      (plan.automatic || []).forEach(item => rulesList.appendChild(el('li', null, item.id + ' · ' + item.title)));
      auto.appendChild(rulesList);
      if (view.profile !== 'source-review') secInfo.appendChild(auto);

      const project = view.project || (state.config.projects || []).find(item => item.id === view.repository.project_id);
      if (project) {
        secInfo.appendChild(el('p', 'body-text mono', '本地仓库：' + project.root));
        secInfo.appendChild(el('p', 'body-text', 'Git 分支：' + project.git_branch + ' · ' + (project.git_dirty ? '含未提交改动' : '工作区干净')));
        if (project.excluded?.length) {
          const excluded = el('details', 'prep-details');
          excluded.appendChild(el('summary', null, '已自动排除 ' + project.excluded.length + ' 项'));
          const list = el('ul', 'plain-list');
          project.excluded.forEach(item => list.appendChild(el('li', 'mono', item.path + ' · ' + item.reason)));
          excluded.appendChild(list);
          secInfo.appendChild(excluded);
        }
      }
      if (view.project_test) secInfo.appendChild(el('p', 'body-text mono', '项目原有测试：' + view.project_test.runtime + ' ' + view.project_test.arguments.join(' ')));
      if (view.project_test && p.profile === "source-review") secInfo.appendChild(el("p","body-text","确认后，工作台还会在两份隔离副本上运行新增回归测试，并对照原版与修复版的结果。"));
      if (view.standard.document) {
        const documentEl = el('details', 'prep-details');
        documentEl.appendChild(el('summary', null, '用户条款：' + view.standard.document.title + ' · ' + view.standard.document.version));
        view.standard.review_requirements.forEach(item => {
          documentEl.appendChild(el('h4', null, item.id + ' · ' + item.title));
          documentEl.appendChild(el('p', 'body-text', item.text));
        });
        secInfo.appendChild(documentEl);
      }

      if (Array.isArray(view.files) && view.files.length) {
        const files = el('details', 'prep-details');
        files.open = true;
        files.appendChild(el('summary', null, '确认发送的源码快照清单（共 ' + view.files.length + ' 个文件）'));
        const list = el('ul', 'plain-list');
        view.files.forEach(file => list.appendChild(el('li', 'mono', file.path + ((view.protected_tests || []).includes(file.path) ? ' · 原始保护文件只读' : ''))));
        files.appendChild(list);
        secInfo.appendChild(files);
      }

      const table = el('table', 'prep-targets');
      const headRow = el('tr'); ['源码文件', '控件 name', '原有可见提示'].forEach(value => headRow.appendChild(el('th', null, value))); table.appendChild(headRow);
      Object.entries(view.targets || {}).forEach(([file, controls]) => Object.entries(controls).forEach(([name, caption]) => { const row = el('tr'); [file, name, caption].forEach(value => row.appendChild(el('td', null, value))); table.appendChild(row); }));
      if (table.rows.length > 1) {
        secInfo.appendChild(el('h4', null, '检测到的表单控件映射'));
        secInfo.appendChild(table);
      }
      panel.appendChild(secInfo);

      const secEvd = el('section', 'prep-section');
      secEvd.appendChild(el('h3', null, '需要补充的证据与发送权限'));
      const pending = plan.needs_evidence || [];
      if (!pending.length) secEvd.appendChild(el('p', 'body-text', '未添加额外法规来源。用户文档的逐条意见会单独进入人工复核。'));
      pending.forEach(item => {
        secEvd.appendChild(el('p', 'body-text', item.title + '：' + item.reason));
        if (item.text) { const quote = el('details', 'prep-details'); quote.append(el('summary', null, '查看提供的原文摘录'), el('p', 'body-text', item.text)); secEvd.appendChild(quote); }
        if (/^https?:[/][/]/i.test(item.source_url || '')) { const linkEl = el('a', null, '条款来源'); linkEl.href = item.source_url; linkEl.target = '_blank'; linkEl.rel = 'noopener noreferrer'; secEvd.appendChild(linkEl); }
      });
      if (plan.scenario) secEvd.appendChild(el('p', 'body-text', '部署／业务场景：' + plan.scenario));
      secEvd.appendChild(el('p', 'body-text', plan.boundary || '仅对所选静态 HTML 的表单提示关联执行自动核查。'));
      secEvd.appendChild(el('p', 'body-text', '实时运行会将选定源码与条款发送到已配置的模型服务，请先核对资料的处理与发送权限。'));
      const agreement = el('label', 'prep-confirm');
      const check = el('input'); check.type = 'checkbox'; check.id = 'prepAgreement'; check.checked = p.checked; check.disabled = p.working;
      const confirm = el('button', 'btn-run', p.working ? '正在确认…' : '确认范围并加入任务');
      confirm.type = 'button'; confirm.id = 'prepConfirm'; confirm.disabled = !p.checked || p.working;
      check.addEventListener('change', () => { p.checked = check.checked; confirm.disabled = !p.checked || p.working; });
      agreement.append(check, document.createTextNode('我已核对源码、条款版本、执行范围与处理权限，确认开始本次审查。'));
      secEvd.append(agreement, confirm);
      confirm.addEventListener('click', confirmPreparation);
      panel.appendChild(secEvd);
      return;
    }

    const secSource = el('section', 'prep-section');
    secSource.appendChild(el('h3', null, '项目来源与文件范围'));
    const sourceLabel = el('label', 'set-h', '来源类型'); sourceLabel.htmlFor = 'prep-source-type';
    const source = el('select', 'case-select'); source.id = 'prep-source-type';
    [['repository', '本地 Git 仓库'], ['files', '选择 HTML 文件快照']].forEach(([value, labelText]) => { const option = el('option', null, labelText); option.value = value; source.appendChild(option); });
    source.value = p.source_type; source.disabled = p.working; source.addEventListener('change', () => { p.source_type = source.value; if (p.source_type === 'files') p.profile = 'html-form-labels'; renderStage(true); });
    secSource.append(sourceLabel, source);
    secSource.appendChild(el('p', 'run-hint', p.source_type === 'repository' ? '读取本地仓库的源码、接口、构建配置和原有测试；自动排除密钥、依赖及生成目录。确认前不会调用模型或修改仓库。' : '系统仅复制你明确选定的文件，确认范围后才会调用模型。'));
    const fields = el('div', 'prep-fields');
    function field(labelText, key, multiline, container = fields) { const box = el('div'); const id = 'prep-' + key; const titleEl = el('label', null, labelText); titleEl.htmlFor = id; const input = el(multiline ? 'textarea' : 'input', 'case-select'); input.id = id; input.value = p[key]; input.disabled = p.working; if (!multiline) input.type = key.includes('url') ? 'url' : 'text'; else input.rows = 3; input.addEventListener('input', () => { p[key] = input.value; }); box.append(titleEl, input); container.appendChild(box); }
    field('项目名称', 'name');
    if (p.source_type === 'repository') {
      field('本地仓库根目录', 'path');
      field('源码范围（可选，一行一个文件或目录；留空扫描仓库）', 'source_paths', true);
      if (p.profile !== 'source-review') field('页面入口（可选，一行一个仓库内 HTML 路径）', 'page_paths', true);
      field('原有测试命令（可选，例如 python -m unittest discover -v）', 'project_test_command');
      if (p.profile === "source-review") fields.appendChild(el("p","proof-note","配置测试后，工作台会在隔离副本中重跑新增用例，对比修复前后。留空只审查源码。"));
    }
    field('仓库地址（可选，仅作来源记录）', 'repository_url');
    secSource.appendChild(fields);
    const picks = el('div', 'prep-fields');
    [['选择 HTML 文件', 'prepFiles', false], ['或选择目录（仅取其中 HTML）', 'prepDirectory', true]].forEach(([labelText, id, directory]) => { const box = el('div'); const titleEl = el('label', null, labelText); titleEl.htmlFor = id; const input = el('input'); input.type = 'file'; input.id = id; input.multiple = true; input.accept = '.html,.htm'; input.disabled = p.working; if (directory) input.setAttribute('webkitdirectory', ''); input.addEventListener('change', () => selectPreparationFiles(input.files)); box.append(titleEl, input); picks.appendChild(box); });
    if (p.source_type === 'files') secSource.appendChild(picks);
    if (p.files.length) {
      const selected = el('ul', 'plain-list'); p.files.forEach(file => selected.appendChild(el('li', 'mono', file.path))); secSource.appendChild(selected);
    }
    panel.appendChild(secSource);

    const secStd = el('section', 'prep-section');
    secStd.appendChild(el('h3', null, '审查方式与版本化条款'));
    const profileLabel = el('label', 'set-h', '审查方式'); profileLabel.htmlFor = 'prep-profile';
    const profile = el('select', 'case-select'); profile.id = 'prep-profile';
    [['source-review', '通用源码＋条款静态审查'], ['web-accessibility', 'Edge 浏览器＋WCAG 规则'], ['html-form-labels', '静态表单提示关联']].filter(([value]) => p.source_type === 'repository' || value !== 'source-review' || value === p.profile).forEach(([value, labelText]) => { const option = el('option', null, labelText); option.value = value; profile.appendChild(option); });
    profile.value = p.profile; profile.disabled = p.working; profile.addEventListener('change', () => { p.profile = profile.value; renderStage(true); });
    secStd.append(profileLabel, profile);
    if (p.profile === 'web-accessibility') {
      const rules = el('details', 'prep-details'); rules.appendChild(el('summary', null, '选择自动规则（已选 ' + p.rule_ids.length + ' 项）'));
      ((state.config.rule_catalog || {}).rules || []).forEach(rule => { const labelEl = el('label', 'prep-confirm'); const check = el('input'); check.type = 'checkbox'; check.checked = p.rule_ids.includes(rule.id); check.disabled = p.working; check.addEventListener('change', () => { p.rule_ids = check.checked ? [...p.rule_ids, rule.id] : p.rule_ids.filter(id => id !== rule.id); rules.querySelector('summary').textContent = '选择自动规则（已选 ' + p.rule_ids.length + ' 项）'; }); labelEl.append(check, document.createTextNode(rule.id + ' · ' + rule.title)); rules.appendChild(labelEl); }); secStd.appendChild(rules);
    } else if (p.profile === 'html-form-labels') secStd.appendChild(el('p', 'run-hint', 'WCAG 2.1／1.3.1：核对表单提示与控件的程序化关联。'));
    const doc = el('details', 'prep-details'); doc.open = p.profile === 'source-review'; doc.appendChild(el('summary', null, p.profile === 'source-review' ? '审查依据：法规、标准或内部规则（必填）' : '加入自己的标准或条款文档'));
    doc.appendChild(documentPicker(p));
    const docFields = el('div', 'prep-fields');
    field('文档名称', 'document_title', false, docFields);
    field('文档版本', 'document_version', false, docFields);
    field('原文来源地址（可选）', 'document_url', false, docFields);
    field('本次审查正文（可粘贴或校正，支持 Markdown 标题和编号段落）', 'document_text', true, docFields);
    docFields.lastElementChild.className = 'prep-text';
    doc.appendChild(docFields); secStd.appendChild(doc);
    const legalLabel = el('label', 'set-h', '法规场景'); legalLabel.htmlFor = 'prepLegal'; const legal = el('select', 'case-select'); legal.id = 'prepLegal';
    [['none', '不附加法规场景'], ['eu-public-web', '欧盟公共部门网站无障碍指令第 4 条']].forEach(([value, text]) => { const option = el('option', null, text); option.value = value; legal.appendChild(option); }); legal.value = p.legal_preset; legal.disabled = p.working; legal.addEventListener('change', () => { p.legal_preset = legal.value; }); if (p.profile !== 'source-review') secStd.append(legalLabel, legal);
    const second = el('div', 'prep-fields'); secStd.appendChild(second);
    field('其他条款来源 URL（可选，按待补证记录）', 'source_url', false, second); field('对应原文摘录（可选）', 'clause_text', true, second); field('部署／业务场景（可选）', 'scenario', true, second);
    const submit = el('button', 'btn-run', p.working ? '正在准备…' : '生成检查范围'); submit.type = 'button'; submit.id = 'prepSubmit'; submit.disabled = p.working || (p.source_type === 'files' && !p.files.length); submit.addEventListener('click', submitPreparation); secStd.appendChild(submit);
    panel.appendChild(secStd);
  }

  function overviewFindingsSection(r) {
    const fs = findings();
    if (!fs.length) return null;
    const sec = el('section', 'ov-findings');
    sec.appendChild(el('h3', 'ssec-h', '审查发现与处置明细（' + fs.length + ' 项）'));
    const list = el('div', 'ov-findings-list');
    const approved = r && r.collaboration && r.collaboration.review_status === 'approve';
    fs.forEach(f => {
      const btn = el('button', 'ov-finding-item');
      btn.type = 'button';
      const main = el('div', 'ov-f-main');
      const top = el('div', 'ov-f-top');
      top.appendChild(stamp(f.id || '—'));
      if (f.severity) top.appendChild(chip('严重度 · ' + label(severityLabel, f.severity), f.severity));
      const rem = f.remediation || {};
      const disp = rem.disposition;
      if (disp && disp.status) {
        if (!disp.current) {
          top.appendChild(chip('关联文件已变化，需更新处置', 'warn'));
        } else if (disp.status === 'addressed') {
          const confirmed = approved && rem.applied !== false;
          top.appendChild(chip(confirmed ? '已复核处理' : '已处理待复核', confirmed ? 'ok' : 'ink'));
        } else if (disp.status === 'needs_decision') {
          top.appendChild(chip('需维护者决策', 'warn'));
        } else {
          top.appendChild(chip('保留观察', 'off'));
        }
      } else if (f.status) {
        top.appendChild(chip(label(findingStatusLabel, f.status), f.status === 'verified' ? 'ok' : f.status === 'patched' ? 'ink' : 'warn'));
      }
      main.appendChild(top);
      main.appendChild(el('span', 'ov-f-title', f.title || '（未提供标题）'));
      const loc = f.file ? f.file + (f.line_start != null ? ':' + f.line_start : '') : '';
      const ref = f.requirement_id ? '依据 ' + f.requirement_id : '';
      if (loc || ref) main.appendChild(el('span', 'ov-f-meta', [loc, ref].filter(Boolean).join(' · ')));
      btn.append(main, icon('next'));
      btn.addEventListener('click', () => selectFinding(f.id, { type: 'overview' }));
      list.appendChild(btn);
    });
    sec.appendChild(list);
    return sec;
  }

  function renderOverview(body) {
    body.replaceChildren();
    const run = state.run;
    const panel = el('div', 'panel');
    body.appendChild(panel);

    const head = el('div', 'pn-head');
    const title = el('div', 'pn-title');
    title.appendChild(el('h2', 'pn-h', '审查总览'));
    title.appendChild(el('p', 'pn-sub', run
      ? (label(modeLabel, run.mode) + ' · ' + caseName(run.case_id) + (run.mode === 'replay' ? ' · 已保存的真实运行记录' : ''))
      : '选择案例与模式后开始运行'));
    head.appendChild(title);

    const r = report();
    const outcome = run && (run.status === 'failed' ? 'failed' : r && r.outcome);
    if (run && (!busy() || outcome)) {
      const oc = el('div', 'ov-outcome');
      if (outcome) oc.appendChild(chip(label(outcomeLabel, outcome), outcomeChip[outcome] || ''));
      else if (run.status === 'failed') oc.appendChild(chip('运行失败', 'bad'));
      if (r && r.agent && r.agent.architecture === 'multi-agent' && r.agent.agents_count) {
        oc.appendChild(chip('多智能体 × ' + r.agent.agents_count, 'ink'));
      }
      if (run.mode === 'replay') oc.appendChild(chip('真实记录回放', 'off'));
      head.appendChild(oc);
    }
    panel.appendChild(head);

    if (!run) { panel.appendChild(renderIdle()); return; }

    const compared = run.report?.comparison;
    if (compared) {
      panel.appendChild(el('p', 'ov-compare-bar', compared.first_review
        ? '本项目首次审查，已建立对比基线。'
        : (compared.scope_changed ? '检查依据已变化，仅比较共同覆盖项。' : '') + '与上次审查相比：新增 ' + compared.new.length + ' 项，仍然观察到 ' + compared.continuing.length + ' 项，本次未再观察到 ' + compared.no_longer_observed.length + ' 项；未比较本次 ' + (compared.uncompared_current || []).length + ' 项、上次 ' + (compared.uncompared_previous || []).length + ' 项。'));
    }

    if (run.recovery_error) {
      if (run.error) panel.appendChild(el('p', 'ov-outcome-note', '任务中断：' + run.error));
      const warning = el('p', 'ov-outcome-note', run.recovery_error);
      warning.setAttribute('role', 'alert');
      panel.appendChild(warning);
      panel.appendChild(buildActions(null));
      return;
    }

    const statusStrip = el('div', 'ov-status-strip');
    const live = el('p', 'ov-live' + (busy() ? ' is-running' : '') + (run.status === 'failed' ? ' is-fail' : ''));
    live.appendChild(el('span', 'live-dot'));
    const liveTextNode = el('span', null, liveLineText());
    liveTextNode.id = 'ovLiveText';
    live.appendChild(liveTextNode);
    statusStrip.appendChild(live);
    panel.appendChild(statusStrip);

    if (run.status === 'failed' && run.error) {
      const pErr = el('p', 'ov-outcome-note');
      pErr.appendChild(document.createTextNode('任务中断：' + run.error));
      if (r) pErr.appendChild(document.createTextNode(' 以下为已采集的部分结果。'));
      panel.appendChild(pErr);
    }

    const facts = buildFacts(r);
    if (facts.length) {
      const dl = el('dl', 'ov-facts');
      facts.forEach(([name, valueNode, cls]) => {
        const d = el('div', 'ov-fact' + (cls ? ' ' + cls : ''));
        d.appendChild(el('dt', null, name));
        const dd = el('dd');
        if (typeof valueNode === 'string') dd.textContent = valueNode;
        else dd.appendChild(valueNode);
        d.appendChild(dd);
        dl.appendChild(d);
      });
      panel.appendChild(dl);
    }

    panel.appendChild(buildActions(r));

    const c = collab();
    const grid = el('div', 'overview-grid');
    const primary = el('div', 'overview-primary');
    const aside = el('aside', 'overview-aside');

    if (run.report?.input_profile === "source-review") {
      const full = run.report;
      const local=run.mode==="replay" && pairedSamples.get(run.case_id)?.result;
      if (local) {
        const present=el("details","proof-tests");
        present.append(el("summary",null,`本次另跑 · ${local.paired.reproduced} 项复现后通过，查看本机结果`),
          pairedResults(local.paired,local.coverage,local.tested_at));
        primary.appendChild(present);
      }
      const summary = full.verification?.final_regression?.paired;
      if (summary || full.clause_coverage?.length) primary.appendChild(pairedResults(summary, full.clause_coverage));
    }
    const findingsBlock = overviewFindingsSection(r);
    if (findingsBlock) primary.appendChild(findingsBlock);
    const clauses = run.report && renderImportedClauses(run.report);
    if (clauses) primary.appendChild(clauses);

    if (!findingsBlock && !clauses && outcome === 'no_findings') {
      primary.appendChild(el('p', 'ov-narrative', '未发现违反所选条款的实现。零发现不等于任务失败，也不构成对系统的整体符合性认证。'));
    }

    if (c) {
      const story = el('div', 'overview-story');
      story.appendChild(collaborationOutputs());
      if (!r?.standard?.document) story.appendChild(standardBrief());
      aside.appendChild(story);
    } else if (r) {
      aside.appendChild(callListSection(buildCalls(run).calls, 'legacy', { type: 'overview' }));
    }

    if (c && c.narrative && c.narrative.summary) {
      const nBox = el('div', 'ov-narrative-box');
      const summary = String(c.narrative.summary);
      nBox.appendChild(el('h3', 'ssec-h', '报告角色摘要'));
      nBox.appendChild(el('p', 'ov-narrative', clipText(summary, 200)));
      if (summary.length > 200) nBox.appendChild(fold('展开完整摘要', 'overview-summary', fb => fb.appendChild(el('p', 'body-text', summary))));
      aside.appendChild(nBox);
    }

    if (primary.childElementCount && aside.childElementCount) {
      grid.append(primary, aside);
      panel.appendChild(grid);
    } else if (primary.childElementCount) {
      panel.appendChild(primary);
    } else if (aside.childElementCount) {
      panel.appendChild(aside);
    }
  }

  function collaborationOutputs() {
    const section = stageSec('四个 Agent 的协作产出');
    section.classList.add('collaboration-outputs');
    const r = report() || {};
    const c = collab() || {};
    const files = (r.changes || []).filter(x => x && x.patch).map(x => x.file).filter(Boolean);
    collabRoles().forEach((role, i) => {
      const latest = latestRunOf(role.id);
      const row = el('button', 'agent-output-row');
      row.type = 'button';
      const identity = el('span', 'agent-output-name');
      const mark = roleIcon(role.id, 'agent-output-mark');
      if (mark) identity.appendChild(mark);
      else identity.appendChild(el('span', 'agent-output-number mono', String(i + 1).padStart(2, '0')));
      identity.appendChild(el('strong', null, role.label || roleLabel(role.id)));
      const output = el('span', 'agent-output-detail');
      let detail = latest ? label(agentRunLabel, latest.status) : '尚未开始';
      if (latest && latest.status === 'completed') {
        if (role.id === 'inspector') detail = findings().length ? findings().length + ' 项发现 · ' + clipText(findings()[0].title || '', 54) : '未记录违反所选条款的实现';
        if (role.id === 'repairer') detail = files.length ? files.join(' · ') : '没有源码变更';
        if (role.id === 'reviewer') detail = reviewStatusText(c);
        if (role.id === 'reporter') detail = c.narrative ? '已整理发现解释、覆盖范围与局限' : '没有提交报告叙述';
      }
      output.textContent = detail;
      row.append(identity, output, icon('next'));
      row.setAttribute('aria-label', (role.label || roleLabel(role.id)) + '产出：' + detail + '，查看阶段详情');
      row.addEventListener('click', () => selectRole(role.id));
      section.appendChild(row);
    });
    return section;
  }

  function buildFacts(r) {
    if (!r) return [];
    const out = [];
    const s = r.summary || {};
    const fs = Array.isArray(r.findings) ? r.findings : [];
    const found = s.findings != null ? s.findings : fs.length;
    if (found != null) out.push(['发现', String(found), null]);
    if (r.summary?.addressed !== undefined) out.push(['已复核处理', String(r.summary.addressed), null]);
    if (r.input_profile === 'source-review' || s.addressed !== undefined) out.push(['变更文件', String((r.changes || []).length), null]);
    else if (s.patched != null) out.push(['已修复', String(s.patched), null]);
    else if (Array.isArray(r.changes)) out.push(['变更文件', String(r.changes.filter(x => x && x.patch).length), null]);

    const gate = gateInfo();
    if (gate.sa != null) {
      const sub = el('span');
      sub.appendChild(document.createTextNode((gate.sb != null ? gate.sb + ' → ' : '') + gate.sa));
      const cmd = gate.after && (gate.after.command || gate.after);
      if (cmd && cmd.returncode != null) {
        sub.appendChild(el('span', 'fact-sub', ' · 返回码 ' + cmd.returncode));
      }
      out.push(['独立验收', sub, gate.pass ? 'is-ok' : gate.bad ? 'is-bad' : null]);
    } else if(gate.sourceReview){
      out.push(['自动条款检查','按原文复核',null]);
    } else if (gate.waiting) {
      out.push(['独立验收', '等待修复后执行', null]);
    }

    // 完整回归、原有测试与命令输出集中在「验收详情」，不常驻总览。
    const c = collab();
    if (c && c.review_status != null) {
      const st = c.review_status;
      out.push(['独立审查', reviewStatusText(c), (st === 'request_changes' || st === 'insufficient_evidence' || (st === 'pending' && c.reviews && c.reviews.length)) ? 'is-warn' : null]);
    }
    return out;
  }

  function checkedArtifacts(run) {
    if (!run || !run.id || !['completed', 'failed'].includes(run.status)) return null;
    if (artifactChecks.has(run.id)) return artifactChecks.get(run.id);
    const check = { status: 'checking', files: new Set(), error: false };
    artifactChecks.set(run.id, check);
    const base = API.runs + '/' + encodeURIComponent(run.id) + '/artifacts/';
    Promise.all(['report.html', 'report.json', 'changes.patch', 'trace.json'].map(async name => {
      try {
        const response = await fetch(base + name, { cache: 'no-store' });
        if (response.ok) check.files.add(name);
        else if (![404, 409].includes(response.status)) check.error = true;
        if (response.body) await response.body.cancel();
      } catch (_) { check.error = true; }
    })).then(() => {
      check.status = 'complete';
      if (state.run && state.run.id === run.id) renderStage(true);
    });
    return check;
  }

  function buildActions(r) {
    const row = el('div', 'ov-actions');
    const run = state.run;
    const artifacts = checkedArtifacts(run);
    if (run?.status === 'failed' && run.mode === 'live' && r?.input_profile === 'source-review' && r.agent) {
      const resume = el('button', 'ov-action is-primary', '继续未完成审查');
      resume.type = 'button'; resume.disabled = state.creating;
      resume.addEventListener('click', () => startRun(run.id)); row.appendChild(resume);
    }
    const projectId=r?.repository?.project_id;
    if(projectId && (state.config?.projects || []).some(project=>project.id===projectId)){const history=el('button','ov-action','查看项目历史');history.type='button';history.addEventListener('click',()=>openProjectHistory(projectId));const refresh=el('button','ov-action','读取当前代码重新检查');refresh.type='button';refresh.disabled=busy();refresh.addEventListener('click',()=>refreshProject(projectId));row.append(history,refresh);
      if(run.mode==='live'&&!busy()&&r.changes?.length&&['verified','no_findings','reviewed'].includes(r.outcome)){const apply=el('button','ov-action','审阅并采纳补丁');apply.type='button';apply.addEventListener('click',openAdoption);row.appendChild(apply);}}

    // Only offer artifacts confirmed by this run's endpoint, including partial failures.
    if (artifacts && artifacts.files.has('report.html')) {
      const base = API.runs + '/' + encodeURIComponent(run.id) + '/artifacts/';
      const a = el('a', 'ov-action is-primary');
      a.href = base + 'report.html';
      a.target = '_blank';
      a.rel = 'noopener';
      a.appendChild(icon('ext'));
      a.appendChild(document.createTextNode('查看完整报告'));
      row.appendChild(a);
    } else if (busy()) {
      const b = el('button', 'ov-action');
      b.type = 'button';
      b.disabled = true;
      b.appendChild(document.createTextNode('报告在运行结束后生成'));
      row.appendChild(b);
    }

    // 验收详情
    if (run) {
      const b = el('button', 'ov-action');
      b.type = 'button';
      b.appendChild(document.createTextNode('验收详情'));
      b.addEventListener('click', () => selectAcceptance());
      row.appendChild(b);
    }

    if (artifacts && artifacts.status === 'checking') row.appendChild(el('span', 'artifact-note', '正在核对可用工件…'));
    else if (artifacts && artifacts.error) {
      const retry = el('button', 'ov-action');
      retry.type = 'button';
      retry.textContent = '重新检查可用工件';
      retry.addEventListener('click', () => { artifactChecks.delete(run.id); renderStage(true); });
      row.appendChild(retry);
    } else if (artifacts && !artifacts.files.has('report.html')) {
      row.appendChild(el('span', 'artifact-note', '本次未生成完整 HTML 报告'));
    }

    // 下载菜单（仅列出已存在的工件）
    if (artifacts && ['report.html', 'report.json', 'changes.patch', 'trace.json'].some(name => artifacts.files.has(name))) {
      const base = API.runs + '/' + encodeURIComponent(run.id) + '/artifacts/';
      const wrap = el('div', 'dl-wrap');
      const btn = el('button', 'ov-action');
      btn.type = 'button';
      btn.setAttribute('aria-expanded', 'false');
      btn.setAttribute('aria-haspopup', 'menu');
      btn.setAttribute('aria-controls', 'downloadMenu');
      btn.appendChild(icon('dl'));
      btn.appendChild(document.createTextNode('下载'));
      wrap.appendChild(btn);
      btn.addEventListener('click', () => {
        const menu = wrap.querySelector('.dl-menu');
        if (menu) { closeDlMenu(wrap); return; }
        const m = el('div', 'dl-menu');
        m.id = 'downloadMenu';
        m.setAttribute('role', 'menu');
        m.setAttribute('aria-label', '下载运行工件');
        [
          ['report.html', '下载 HTML 报告'],
          ['report.json', '下载 report.json'],
          ['changes.patch', '下载补丁 changes.patch'],
          ['trace.json', '下载调用轨迹 trace.json'],
        ].filter(([route]) => artifacts.files.has(route)).forEach(([route, text]) => {
          const a = el('a');
          a.setAttribute('role', 'menuitem');
          a.href = base + route;
          a.setAttribute('download', route);
          a.appendChild(icon('dl'));
          a.appendChild(document.createTextNode(text));
          a.addEventListener('click', () => closeDlMenu(wrap, true));
          m.appendChild(a);
        });
        m.appendChild(el('p', 'dl-note', '来自本次真实运行的服务端工件'));
        wrap.appendChild(m);
        btn.setAttribute('aria-expanded', 'true');
        m.addEventListener('keydown', e => {
          const items = Array.from(m.querySelectorAll('[role="menuitem"]'));
          const i = items.indexOf(document.activeElement);
          let next;
          if (e.key === 'ArrowDown') next = (i + 1) % items.length;
          else if (e.key === 'ArrowUp') next = (i - 1 + items.length) % items.length;
          else if (e.key === 'Home') next = 0;
          else if (e.key === 'End') next = items.length - 1;
          if (next != null) { e.preventDefault(); items[next].focus(); }
        });
        m.querySelector('a').focus();
      });
      btn.addEventListener('keydown', e => {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault();
          if (!wrap.querySelector('.dl-menu')) btn.click();
          const items = wrap.querySelectorAll('[role="menuitem"]');
          if (items.length) items[e.key === 'ArrowUp' ? items.length - 1 : 0].focus();
        }
      });
      wrap.addEventListener('focusout', e => {
        if (!wrap.contains(e.relatedTarget)) closeDlMenu(wrap);
      });
      row.appendChild(wrap);
    }

    return row;
  }

  function closeDlMenu(wrap, refocus) {
    if (!wrap || wrap.dataset.closingDownload === '1') return;
    wrap.dataset.closingDownload = '1';
    try {
      const m = wrap.querySelector('.dl-menu');
      const btn = wrap.querySelector('.ov-action');
      if (btn) {
        btn.setAttribute('aria-expanded', 'false');
        if (refocus) btn.focus({ preventScroll: true });
      }
      // Removal can synchronously fire focusout; prevent a second removal in that handler.
      if (m) m.remove();
    } finally {
      delete wrap.dataset.closingDownload;
    }
  }

  document.addEventListener('click', (e) => {
    document.querySelectorAll('.dl-wrap').forEach((w) => {
      if (!w.contains(e.target)) closeDlMenu(w);
    });
  }, true);

  /* 空闲引导：如实说明流程，不摆虚假状态 */
  function renderIdle() {
    const wrap = el('div', 'ov-idle');
    const cfg = state.config || {};
    const caseId = currentCase();
    const caseObj = (cfg.cases || []).find((c) => c.id === caseId);

    if (caseObj && caseObj.task) {
      const q = el('div', 'task-quote');
      q.appendChild(el('span', 'tq-label', '任务（只读 · 由后端定义）'));
      q.appendChild(document.createTextNode(caseObj.task));
      wrap.appendChild(q);
    }

    wrap.appendChild(el('h2', null, '从一次运行开始'));
    wrap.appendChild(el('p', null, '检查源码 → 修复问题 → 独立审查 → 整理报告。宿主负责修复前后验收，不作为第五个智能体。点击上方阶段查看产出，调用记录按需展开。'));
    wrap.appendChild(el('p', null, '在「运行设置」选择案例与模式，再点击顶栏运行按钮。回放展示已保存的真实运行，不调用模型；实时运行会调用真实模型。'));
    return wrap;
  }

  /* ---------- 审查依据：使用本次报告的版本与条款，不从当前配置覆盖历史记录 ---------- */

  function standardBrief(requirementId) {
    const r = report();
    const selected = state.config && (state.config.cases || []).find(c => c.id === currentCase());
    const std = (r ? r.standard : selected && selected.standard || state.config && state.config.standard) || {};
    const all = [...(std.requirements || []), ...(std.review_requirements || [])].filter(x => x && typeof x === 'object');
    const reqs = requirementId == null ? all : all.filter(x => x.id === requirementId);
    const section = stageSec('审查依据');
    section.classList.add('basis-brief');
    const heading = section.querySelector('.ssec-h');
    heading.prepend(icon('book'));
    const header = el('div', 'basis-head');
    header.appendChild(heading);
    const name = [std.name, std.version].filter(Boolean).join(' ');
    if (name) header.appendChild(el('p', 'basis-standard', name));
    section.appendChild(header);
    if (!reqs.length) {
      section.appendChild(el('p', 'basis-summary', requirementId ? '报告未提供条款 ' + requirementId + ' 的正文。' : '本次记录尚未提供条款内容。'));
      return section;
    }
    reqs.forEach(req => {
      const item = el('div', 'basis-entry');
      if (req.id) item.appendChild(el('span', 'basis-id mono', req.id));
      const content = el('div', 'basis-content');
      if (!req.id) item.classList.add('basis-entry-no-id');
      if (req.title) content.appendChild(el('p', 'basis-heading', req.title));
      content.appendChild(el('p', 'basis-summary', req.summary_zh || req.text || '条款摘要未提供。'));
      const url = req.source_url || std.source_url;
      if (typeof url === 'string' && /^https?:\/\//i.test(url)) {
        const link = el('a', 'basis-source', '条款原文与出处');
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.appendChild(icon('ext'));
        content.appendChild(link);
      }
      item.appendChild(content);
      section.appendChild(item);
    });
    if (std.legal_context) {
      const legal = std.legal_context;
      section.appendChild(el('h4', null, '法规适用场景 · ' + legal.name + ' · ' + legal.article_id));
      section.appendChild(el('p', 'basis-summary', legal.scenario));
      section.appendChild(el('p', 'basis-summary', '技术检查结果与实际法律适用分别记录；法律适用待结合部署确认。'));
      if (typeof legal.source_url === 'string' && /^https?:[/][/]/i.test(legal.source_url)) {
        const link = el('a', 'basis-source', '官方法条原文');
        link.href = legal.source_url; link.target = '_blank'; link.rel = 'noopener noreferrer';
        section.appendChild(link);
      }
    }
    if (Array.isArray(std.evidence_needed) && std.evidence_needed.length) {
      section.appendChild(el('h4', null, '需要补充的证据'));
      std.evidence_needed.forEach(item => {
        section.appendChild(el('p', 'basis-summary', item.title + '：' + item.reason));
        if (item.text) { const quote = el('details'); quote.append(el('summary', null, '查看提供的原文摘录'), el('p', null, item.text)); section.appendChild(quote); }
      });
    }
    return section;
  }

  /* ---------- 角色身份：阶段头部、总览产出与交接共用的标记 ---------- */

  const ROLE_ICON_KEY = { inspector: 'inspect', repairer: 'repair', reviewer: 'review', reporter: 'report' };
  const ROLE_DUTY = {
    inspector: ['条款 + 源码', '检查 Agent', '问题证据'],
    repairer: ['发现 / 审查意见', '修复 Agent', '补丁 + 自测'],
    reviewer: ['原始代码 + 补丁 / 宿主结果', '独立审查 Agent', '审查决定'],
    reporter: ['发现 + 验收 / 审查', '报告 Agent', '可追溯报告'],
  };

  function roleIcon(id, cls) {
    const key = ROLE_ICON_KEY[id];
    if (!key || !ICONS[key]) return null;
    const w = el('span', (cls ? cls + ' ' : '') + 'ic-w');
    w.innerHTML = ICONS[key]; // 常量图标，无模型内容
    return w;
  }

  /* 职责流：静态分工的输入 → 角色 → 交付，不表示某次读取已经完成。 */
  function roleDutyFlow(id) {
    const duty = ROLE_DUTY[id];
    if (!duty) return null;
    const flow = el('p', 'role-duty');
    flow.appendChild(el('span', 'duty-cap', '职责'));
    const node = (text, cls) => el('span', 'duty-node ' + cls, text);
    flow.appendChild(node(duty[0], 'duty-in'));
    flow.appendChild(el('span', 'duty-arrow', '→'));
    const agentNode = node(duty[1], 'duty-agent');
    const agentMark = roleIcon(id, 'duty-role-ic');
    if (agentMark) agentNode.insertBefore(agentMark, agentNode.firstChild);
    flow.appendChild(agentNode);
    flow.appendChild(el('span', 'duty-arrow', '→'));
    flow.appendChild(node(duty[2], 'duty-out'));
    return flow;
  }

  /* 阶段头部：角色身份、职责流和真实运行指标。 */
  function roleIdentityHead(id, info) {
    const { role, runs, latest, own, name } = info;
    const head = el('div', 'pn-head role-head');
    const idBox = el('div', 'role-id');
    const badge = roleIcon(id, 'role-badge');
    if (badge) idBox.appendChild(badge);
    const title = el('div', 'pn-title role-title');
    title.appendChild(el('h2', 'pn-h', name));
    idBox.appendChild(title);
    head.appendChild(idBox);
    // 已有职责图的完整描述保留给读屏；未知角色仍展示原始说明。
    if (role && role.description) head.appendChild(el('p', ROLE_DUTY[id] ? 'sr-only' : 'pn-sub role-fallback', role.description));

    const att = Math.max(runs.length, (latest && Number(latest.attempt)) || 0);
    const st = latest ? latest.status : null;
    const dur = latest ? timeDiffSec(latest.started_at, latest.ended_at) : null;

    const cell = (dtText, nodes, cls) => {
      const c = el('div', 'rm-cell' + (cls ? ' ' + cls : ''));
      c.appendChild(el('dt', null, dtText));
      const dd = el('dd');
      nodes.forEach((n) => dd.appendChild(n));
      c.appendChild(dd);
      return c;
    };

    // Agent 阶段完成用中性色，与验证通过的绿色分开。
    const stText = st == null ? '未开始' : label(agentRunLabel, st);
    const stChip = chip(stText, st === 'failed' ? 'bad' : st === 'running' ? 'run' : st === 'completed' ? undefined : 'off');
    const stIcon = icon(st === 'failed' ? 'failx' : st === 'completed' ? 'check' : 'dot');
    const stCls = st === 'failed' ? 'is-failed' : st === 'running' ? 'is-run' : '';

    const meter = el('dl', 'role-meter');
    meter.appendChild(cell('状态', [stIcon, stChip], stCls));
    // 最新一次耗时与跨次累计调用口径不同，多次尝试时分别标注。
    if (att > 1) meter.appendChild(cell('尝试', [el('span', 'rm-num', '第 ' + att + ' 次')]));
    meter.appendChild(cell(att > 1 ? '本次耗时' : '耗时', [icon('clock'), el('span', 'rm-num', dur == null ? '—' : fmtSec(dur))]));
    meter.appendChild(cell(att > 1 ? '累计调用' : '调用', [icon('terminal'), el('span', 'rm-num', own.length + ' 次')]));
    if (latest && latest.started_at) meter.title = fmtTime(latest.started_at) + (latest.ended_at ? ' – ' + fmtTime(latest.ended_at) : '');
    head.appendChild(meter);

    const duty = roleDutyFlow(id);
    if (duty) head.appendChild(duty);
    return head;
  }

  /* ---------- 阶段视图（角色详情） ---------- */

  function renderRoleView(body, id) {
    body.replaceChildren();
    const c = collab();
    const roles = collabRoles().length ? collabRoles() : ((state.config && state.config.collaboration && state.config.collaboration.roles) || []);
    const role = roles.find((x) => x && x.id === id) || null;
    const runs = roleRuns(id);
    const latest = runs.length ? runs[runs.length - 1] : null;
    const name = (role && role.label) || roleLabelFallback[id] || id;
    const own = buildCalls(state.run).calls.filter((x) => x.actor === id);

    const panel = el('div', 'panel');
    body.appendChild(panel);
    stageNavBar(panel, {});

    panel.appendChild(roleIdentityHead(id, { role, runs, latest, own, name }));

    const layout = el('div', 'stage-layout');
    const outputs = el('div', 'stage-output');
    const evidence = el('aside', 'stage-evidence');
    evidence.setAttribute('aria-label', name + '运行证据');
    layout.append(outputs, evidence);
    panel.appendChild(layout);

    /* 产出与紧凑调用列表同时可见；仅长会话原文按需读取。 */

    if (id === 'inspector') {
      outputs.appendChild(standardBrief());
      const fs = findings();
      const sec = stageSec('检查发现（' + fs.length + ' 项）');
      if (fs.length) {
        const list = el('div', 'findings');
        fs.forEach((f) => {
          const b = el('button', 'finding-row');
          b.type = 'button';
          const top = el('div', 'fr-top');
          top.appendChild(stamp(f.id || ''));
          if (f.severity) top.appendChild(chip(label(severityLabel, f.severity), f.severity));
          if (f.status) top.appendChild(chip(label(findingStatusLabel, f.status), f.status));
          b.appendChild(top);
          b.appendChild(el('span', 'fr-title', f.title || ''));
          const loc = f.file ? f.file + (f.line_start != null ? ':' + f.line_start : '') : '';
          const ref = f.requirement_id ? '依据条款 ' + f.requirement_id : '';
          if (loc || ref) b.appendChild(el('span', 'fr-loc', [loc, ref].filter(Boolean).join(' · ')));
          b.addEventListener('click', () => selectFinding(f.id, { type: 'role', id }));
          const item = el('article', 'finding-item');
          item.appendChild(b);
          if (f.evidence && f.evidence.explanation) item.appendChild(el('p', 'finding-explanation', f.evidence.explanation));
          if (f.evidence && f.evidence.snippet) {
            const source = el('figure', 'finding-source');
            const caption = el('figcaption', 'source-caption');
            caption.appendChild(icon('code'));
            caption.appendChild(el('span', 'mono', loc || '源码证据'));
            source.append(caption, el('pre', 'source-preview', f.evidence.snippet));
            item.appendChild(source);
          }
          list.appendChild(item);
        });
        sec.appendChild(list);
      } else {
        sec.appendChild(el('p', 'empty', busy() ? '检查员尚未记录发现。' : '本次运行没有发现条目。'));
      }
      outputs.appendChild(sec);
    }

    if (id === 'repairer') {
      const commandCalls = own.filter(x => x.tool === 'run_command');
      const tests = stageSec('智能体自测');
      tests.classList.add('self-test-evidence');
      if (commandCalls.length) {
        const sequence = el('ol', 'test-sequence');
        commandCalls.forEach((call, i) => {
          const result = call.result;
          const known = result && result.returncode != null && !result.timed_out && !result.cancelled;
          const text = !known ? (call.status === 'running' ? '执行中' : '未取得完整结果') : result.returncode === 0 ? '通过' : '未通过';
          const item = el('li');
          const button = el('button', 'test-step' + (known ? result.returncode === 0 ? ' is-pass' : ' is-fail' : ''));
          button.type = 'button';
          button.append(el('span', 'test-step-index', '第 ' + (i + 1) + ' 次'), el('strong', null, text));
          if (known) button.appendChild(el('span', 'mono', '退出码 ' + result.returncode));
          button.setAttribute('aria-label', '第 ' + (i + 1) + ' 次智能体自测：' + text + '，查看命令输出');
          button.addEventListener('click', () => selectCall(call.key, { type: 'role', id }));
          item.appendChild(button);
          sequence.appendChild(item);
        });
        tests.appendChild(sequence);
        tests.appendChild(el('p', 'test-note', '按实际执行顺序展示；宿主独立验收在流程中单列。'));
      } else tests.appendChild(el('p', 'empty', busy() ? '尚未执行测试命令。' : '本次未记录智能体自测命令。'));
      outputs.appendChild(tests);
      const changes = (report() && report().changes) || [];
      const files = changes.filter(x => x && x.patch);
      if (files.length) {
        const selected = files.find(x => x.file === state.view.file) || files[0];
        const sec = stageSec('实际变更（' + files.length + ' 个文件）');
        const tabs = el('div', 'change-files');
        tabs.setAttribute('aria-label', '查看变更文件');
        files.forEach(change => {
          const button = el('button', 'change-file', change.file || '变更文件');
          button.type = 'button';
          button.setAttribute('aria-pressed', String(change === selected));
          button.addEventListener('click', () => {
            state.view = { type: 'role', id, file: change.file };
            renderStage(true);
            notifyView();
          });
          tabs.appendChild(button);
        });
        sec.appendChild(tabs);
        const cur = selected;

        sec.appendChild(patchSection('实际补丁 · ' + (cur.file || ''), cur.patch));
        const hashes = el('details', 'change-hashes');
        hashes.dataset.fold = 'hashes:' + (cur.file || '');
        if (state.openFolds.has(hashes.dataset.fold)) hashes.open = true;
        hashes.appendChild(el('summary', null, '内容指纹'));
        hashes.appendChild(el('p', 'mono', '修复前 ' + (cur.before_sha256 === null ? '原文件不存在' : cur.before_sha256 || '未提供')));
        hashes.appendChild(el('p', 'mono', '修复后 ' + (cur.after_sha256 === null ? '文件已删除' : cur.after_sha256 || '未提供')));
        sec.appendChild(hashes);
        outputs.appendChild(sec);
      } else {
        const sec = stageSec('实际变更');
        sec.appendChild(el('p', 'empty', busy() ? '修复员尚未写入变更。' : '本次运行没有源码变更（报告可能仍生成了说明）。'));
        outputs.appendChild(sec);
      }
    }

    if (id === 'reviewer') {
      const reviews = (c && Array.isArray(c.reviews)) ? c.reviews : [];
      const sec = stageSec('独立审查（与宿主验收相互独立）');
      if (reviews.length) {
        const wrap = el('div', 'rv-runs');
        const current = c.review_status;
        const verdict = el('p', 'review-current');
        verdict.append(el('span', null, '当前结论'), el('strong', current === 'approve' ? 'status-ok' : 'status-warning', reviewStatusText(c)));
        sec.appendChild(verdict);
        sec.appendChild(reviewReadingEvidence(own, { type: 'role', id }));
        reviews.forEach((rvw, i) => {
          const block = el('div', 'rv-run');
          const isCurrent = i === reviews.length - 1 && current === rvw.decision;
          const top = el('div', 'rv-run-top');
          top.appendChild(stamp('第 ' + (rvw.attempt || 1) + ' 次审查'));
          if (rvw.decision != null) top.appendChild(chip(label(reviewDecisionLabel, rvw.decision), isCurrent && rvw.decision === 'approve' ? 'ink' : 'warn'));
          if (!isCurrent) top.appendChild(el('span', 'status-warning', current === 'pending' ? '历史结论 · 源码或证据变化后需重新审查' : '历史记录 · 非当前结论'));
          block.appendChild(top);
          if (rvw.summary) reviewParagraphs(rvw.summary).forEach(text => block.appendChild(el('p', 'rv-sum', text)));
          else block.appendChild(el('p', 'rv-sum rv-sum-empty', '（审查意见未提交文字说明）'));
          if (Array.isArray(rvw.issues) && rvw.issues.length) {
            rvw.issues.forEach((it) => block.appendChild(issueRow(it && it.finding_id, it && it.detail, id)));
          }
          wrap.appendChild(block);
        });
        sec.appendChild(wrap);
      } else {
        sec.appendChild(el('p', 'empty', busy() ? '审查员尚未提交结论。' : '本次运行没有审查记录。'));
      }
      outputs.appendChild(sec);
    }

    if (id === 'reporter') {
      outputs.appendChild(standardBrief());
      const nr = c && c.narrative;
      const sec = stageSec('报告叙述');
      sec.classList.add('report-narrative');
      if (nr && (nr.summary || nr.scope || (Array.isArray(nr.findings) && nr.findings.length))) {
        narrativeSections(sec, nr, id);
      } else {
        sec.appendChild(el('p', 'empty', busy() ? '报告员尚未提交叙述。' : '本次运行没有报告叙述。'));
      }
      outputs.appendChild(sec);
      outputs.appendChild(buildActions(report()));
    }

    evidence.appendChild(callListSection(own, id, { ...state.view }));

    const hs = handoffListOf().filter((h) => h && (h.from === id || h.to === id));
    if (hs.length) {
      const handoffs = stageSec('交接记录');
      hs.forEach((h) => {
        const row = el('div', 'rv-flow');
        const route = el('div', 'handoff-route');
        [h.from, h.to].forEach((rid, k) => {
          if (k) route.appendChild(el('span', 'h-arrow', '→'));
          const part = el('span', 'h-role');
          const partIcon = roleIcon(rid || '', 'h-role-ic');
          if (partIcon) part.appendChild(partIcon);
          part.appendChild(document.createTextNode(roleLabel(rid || '')));
          route.appendChild(part);
        });
        row.appendChild(route);
        if (h.reason) row.appendChild(el('p', 'h-txt', h.reason));
        if (h.time) row.appendChild(el('span', 'm-time', fmtTime(h.time)));
        handoffs.appendChild(row);
      });
      evidence.appendChild(handoffs);
    }
    if (role && Array.isArray(role.permissions) && role.permissions.length) {
      const permissions = stageSec('可用工具');
      permissions.appendChild(capabilityStrip(role.permissions));
      evidence.appendChild(permissions);
    }

    /* 会话总结可能很长；它不遮挡任何产出、调用或交接信息。 */

    if (runs.length && runs.some(r => r.summary || r.error)) {
      evidence.appendChild(fold('原始会话记录（' + runs.length + ' 次）', 'runs:' + id, (fb) => {
        const rv = el('div', 'rv-runs');
        runs.forEach((r) => {
          const block = el('div', 'rv-run');
          const top = el('div', 'rv-run-top');
          top.appendChild(stamp('第 ' + (r.attempt || 1) + ' 次'));
          top.appendChild(chip(label(agentRunLabel, r.status), r.status === 'failed' ? 'bad' : r.status === 'running' ? 'run' : 'off'));
          const dur = timeDiffSec(r.started_at, r.ended_at);
          if (dur != null) top.appendChild(el('span', 'm-time', fmtSec(dur)));
          block.appendChild(top);
          if (r.summary) block.appendChild(el('p', 'rv-sum', r.summary));
          if (r.error) block.appendChild(el('p', 'rv-err', '错误：' + r.error));
          if (r.id) {
            const sid = String(r.id);
            const ag = el('p', 'rv-agent', '会话 ' + (sid.length > 36 ? sid.slice(0, 36) + '…' : sid));
            ag.title = sid;
            block.appendChild(ag);
          }
          rv.appendChild(block);
        });
        fb.appendChild(rv);
      }));
    }

  }

  function reviewParagraphs(text) {
    const sentences = String(text).match(/[^。！？]+[。！？]*/g) || [String(text)];
    const paragraphs = [];
    let current = '';
    sentences.forEach(sentence => {
      if (current && current.length + sentence.length > 160) { paragraphs.push(current); current = ''; }
      current += sentence;
    });
    if (current) paragraphs.push(current);
    return paragraphs;
  }

  /* 数据模型按实际成功返回归组；读取次数不代表已完整阅读整个文件。 */
  function reviewMaterialGroups(calls) {
    const groups = [
      { tool: 'read_file', field: 'path', name: '条款与当前文件', icon: 'code', items: [] },
      { tool: 'read_baseline', field: 'path', name: '原始版本', icon: 'back', items: [] },
      { tool: 'read_evidence', field: 'section', name: '交接证据', icon: 'shield', items: [] },
    ];
    groups.forEach(group => {
      const byTarget = new Map();
      calls.forEach(call => {
        const result = call.result;
        if (call.tool !== group.tool || call.status !== 'done' || result == null || (typeof result === 'object' && (result.error || result.ok === false || result.success === false))) return;
        const target = call.args && call.args[group.field];
        if (target == null || target === '') return;
        const key = String(target);
        if (!byTarget.has(key)) {
          const item = { key, name: group.field === 'section' ? label(evidenceSectionLabel, key) : key, calls: [], truncated: false };
          byTarget.set(key, item);
          group.items.push(item);
        }
        const item = byTarget.get(key);
        item.calls.push(call);
        item.truncated = item.truncated || !!(result && result.truncated);
      });
    });
    return groups;
  }

  function reviewReadingEvidence(calls, back) {
    const materials = el('div', 'review-materials');
    materials.setAttribute('aria-label', '审查读取记录');
    reviewMaterialGroups(calls).forEach(group => {
      const section = el('section', 'material-group');
      const title = el('h4', 'material-heading');
      title.append(icon(group.icon), el('span', null, group.name), el('span', 'material-count mono', String(group.items.length)));
      section.appendChild(title);
      const list = el('ul', 'material-list');
      group.items.forEach(item => {
        const li = el('li');
        const first = item.calls[0];
        const button = el('button', 'material-file');
        button.type = 'button';
        button.appendChild(el('span', group.field === 'path' ? 'material-path mono' : 'material-path', item.name));
        const meta = el('span', 'material-file-meta');
        meta.appendChild(el('span', 'mono', 'C' + String(first.seq).padStart(2, '0')));
        if (item.calls.length > 1) meta.appendChild(el('span', null, item.calls.length + ' 次读取'));
        if (item.truncated) meta.appendChild(el('span', 'status-warning', '含截断返回'));
        button.appendChild(meta);
        button.setAttribute('aria-label', item.name + '，查看读取记录');
        button.addEventListener('click', () => selectCall(first.key, back));
        li.appendChild(button);
        list.appendChild(li);
      });
      section.appendChild(list);
      if (!group.items.length) section.appendChild(el('p', 'material-empty', '未记录成功读取'));
      materials.appendChild(section);
    });
    return materials;
  }

  /* 工具元数据与角色解耦，能力条和动作时间线共用。未知工具保留原名。 */
  const TOOL_GROUPS = {
    read: { name: '读取', icon: 'book' }, search: { name: '搜索', icon: 'inspect' },
    edit: { name: '修改', icon: 'repair' }, execute: { name: '执行', icon: 'terminal' },
    submit: { name: '提交', icon: 'report' }, other: { name: '其他工具', icon: 'code' },
  };
  const TOOL_GROUP_KEY = {
    list_files: 'read', read_file: 'read', read_baseline: 'read', read_evidence: 'read',
    search_text: 'search', write_file: 'edit', replace_text: 'edit', run_command: 'execute',
    record_finding: 'submit', submit_review: 'submit', submit_report: 'submit',
  };

  function toolPresentation(tool) {
    const key = Object.prototype.hasOwnProperty.call(TOOL_GROUP_KEY, tool) ? TOOL_GROUP_KEY[tool] : 'other';
    return { key, ...TOOL_GROUPS[key] };
  }

  function capabilityModel(permissions) {
    const groups = new Map();
    (Array.isArray(permissions) ? [...new Set(permissions)] : []).forEach(tool => {
      if (typeof tool !== 'string' || !tool) return;
      const info = toolPresentation(tool);
      if (!groups.has(info.key)) groups.set(info.key, { ...info, tools: [] });
      groups.get(info.key).tools.push(tool);
    });
    return [...groups.values()];
  }

  function capabilityStrip(permissions) {
    const strip = el('div', 'capability-strip');
    const groups = capabilityModel(permissions);
    groups.forEach(group => {
      const item = el('div', 'capability-group');
      const name = el('div', 'capability-name');
      name.append(icon(group.icon), el('strong', null, group.name));
      const tools = el('ul', 'capability-tools');
      group.tools.forEach(tool => tools.appendChild(el('li', null, label(toolLabel, tool))));
      item.append(name, tools);
      strip.appendChild(item);
    });
    if (!groups.length) strip.appendChild(el('p', 'empty', '未提供工具权限。'));
    return strip;
  }

  function callResultState(call) {
    if (call.status === 'running') return { kind: 'run', text: '执行中', icon: 'dot' };
    if (call.status === 'interrupted') return { kind: 'warn', text: '结果未知', icon: 'dot' };
    if (call.status === 'failed') return { kind: 'fail', text: '调用失败', icon: 'failx' };
    if (call.status !== 'done') return { kind: 'off', text: '状态未知', icon: 'dot' };
    const result = call.result;
    if (result && result.timed_out) return { kind: 'fail', text: '超时', icon: 'failx' };
    if (result && result.cancelled) return { kind: 'warn', text: '已取消', icon: 'dot' };
    if (result && (result.error || result.ok === false || result.success === false)) return { kind: 'fail', text: '返回错误', icon: 'failx' };
    if (call.tool === 'run_command' && result && result.returncode != null) {
      return { kind: Number(result.returncode) === 0 ? 'done' : 'fail', text: '退出 ' + result.returncode, icon: Number(result.returncode) === 0 ? 'check' : 'failx' };
    }
    return { kind: 'done', text: '完成', icon: 'check' };
  }

  function callListSection(own, id, back) {
    const section = stageSec('调用记录 · ' + own.length + ' 次');
    section.querySelector('.ssec-h').prepend(icon('terminal'));
    if (!own.length) {
      section.appendChild(el('p', 'empty', '该角色尚未产生工具调用。'));
      return section;
    }
    const list = el('ol', 'call-track');
    own.forEach(call => {
      const info = toolPresentation(call.tool), status = callResultState(call);
      const item = el('li', 'call-track-item');
      const button = el('button', 'call-track-action');
      button.type = 'button';
      const symbol = el('span', 'call-track-symbol');
      symbol.appendChild(icon(info.icon));
      const content = el('span', 'call-track-content');
      const heading = el('span', 'call-track-heading');
      heading.append(el('span', 'call-track-number mono', 'C' + String(call.seq).padStart(2, '0')), el('span', 'call-track-tool', label(toolLabel, call.tool)));
      const result = el('span', 'call-track-status is-' + status.kind);
      result.append(icon(status.icon), el('span', null, status.text));
      heading.appendChild(result);
      content.appendChild(heading);
      const summary = callSummary(call);
      if (summary) content.appendChild(el('span', 'call-track-target', summary));
      button.append(symbol, content);
      button.setAttribute('aria-label', 'C' + String(call.seq).padStart(2, '0') + ' ' + label(toolLabel, call.tool) + (summary ? ' ' + summary : '') + '，' + status.text + '，点击查看调用详情');
      button.addEventListener('click', () => selectCall(call.key, back));
      item.appendChild(button);
      list.appendChild(item);
    });
    section.appendChild(list);
    return section;
  }

  /* ---------- 发现视图 ---------- */

  function renderFindingView(body, f) {
    body.replaceChildren();
    const panel = el('div', 'panel');
    body.appendChild(panel);
    stageNavBar(panel, {});

    const head = el('div', 'pn-head');
    const title = el('div', 'pn-title');
    const line1 = el('div', 'chips-row');
    line1.appendChild(stamp(f.id || '', true));
    if (f.severity) line1.appendChild(chip(label(severityLabel, f.severity), f.severity));
    if (f.status) line1.appendChild(chip(label(findingStatusLabel, f.status), f.status));
    title.appendChild(line1);
    title.appendChild(el('h2', 'dhead-title', f.title || ''));
    head.appendChild(title);
    panel.appendChild(head);

    renderFindingBody(panel, f);
  }

  function renderFindingBody(body, f) {
    const disposition=f.remediation?.disposition;
    if(disposition){
      const approved=(state.run.report||state.run.preview)?.collaboration?.review_status==='approve';
      const label=disposition.current?({addressed:approved?'已处理并通过复核':'已处理，待独立复核',retained:'保留',needs_decision:'需维护者决策'}[disposition.status]):'关联文件已变化，需更新处置';
      body.appendChild(el('p','body',label+' · '+disposition.reason));
    }
    if (f.requirement_id) body.appendChild(standardBrief(f.requirement_id));
    body.appendChild(findingEvidenceTrail(f));

    const tabs = el('div', 'tabs');
    tabs.setAttribute('role', 'tablist');
    tabs.setAttribute('aria-label', '发现证据视图');
    const tabDefs = [['evidence', '源码证据'], ['patch', '修复补丁'], ['tests', '验证测试']];
    tabDefs.forEach(([id, text]) => {
      const b = el('button', 'tab');
      b.type = 'button';
      b.dataset.tab = id;
      b.id = 'tab-' + id;
      b.setAttribute('aria-controls', 'pane-' + id);
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', state.activeTab === id ? 'true' : 'false');
      b.tabIndex = state.activeTab === id ? 0 : -1;
      b.textContent = text;
      b.addEventListener('click', () => selectTab(id, false));
      b.addEventListener('keydown', tabKeydown);
      tabs.appendChild(b);
    });
    body.appendChild(tabs);

    const panes = el('div');
    tabDefs.forEach(([id]) => {
      const p = el('div', 'pane');
      p.id = 'pane-' + id;
      p.setAttribute('aria-labelledby', 'tab-' + id);
      p.setAttribute('role', 'tabpanel');
      p.tabIndex = 0;
      p.hidden = state.activeTab !== id;
      panes.appendChild(p);
    });
    body.appendChild(panes);

    renderPaneEvidence($('#pane-evidence'), f);
    renderPanePatch($('#pane-patch'), f);
    renderPaneTests($('#pane-tests'), f);
  }

  /* 发现的四类证据关系。补丁仅来自本项 remediation，测试仅来自本项 tests。 */
  function findingEvidenceModel(f) {
    const rem = f.remediation || {};
    const files = Array.isArray(rem.changed_files) ? [...new Set(rem.changed_files.filter(Boolean))] : [];
    const patch = (!rem.disposition || rem.applied === true) && typeof rem.patch === 'string' && rem.patch.trim().length > 0;
    const tests = Array.isArray(f.tests) ? f.tests : [];
    const results = tests.map(t => resultState(t && t.after));
    const passed = results.filter(r => r.kind === 'pass').length;
    const known = results.filter(r => r.kind === 'pass' || r.kind === 'fail').length;
    const loc = f.file ? f.file + (f.line_start != null ? ':' + f.line_start + (f.line_end != null && f.line_end !== f.line_start ? '–' + f.line_end : '') : '') : '未提供位置';
    return [
      { name: '条款', icon: 'book', detail: f.requirement_id || '未关联条款', available: !!f.requirement_id },
      { name: '源码', icon: 'code', detail: loc, available: !!(f.file || f.evidence && f.evidence.snippet), tab: 'evidence' },
      { name: '补丁', icon: 'repair', detail: patch ? files.length ? files.length + ' 个文件' : '已记录补丁' : '未附补丁', meta: patch ? rem.applied === true ? '已应用' : rem.applied === false ? '建议方案' : '应用状态未提供' : '', available: patch, tab: 'patch' },
      { name: '测试', icon: 'terminal', detail: tests.length ? known ? passed + '/' + tests.length + ' 通过' : tests.length + ' 项 · 修复后结果未记录' : '未附测试', available: tests.length > 0, tab: 'tests' },
    ];
  }

  function findingEvidenceTrail(f) {
    const nav = el('nav', 'finding-evidence');
    nav.setAttribute('aria-label', '发现证据关联');
    const list = el('ol', 'finding-trail');
    findingEvidenceModel(f).forEach(node => {
      const li = el('li', 'finding-trail-step' + (node.available ? '' : ' is-unavailable'));
      const item = el(node.tab && node.available ? 'button' : 'div', 'finding-trail-node');
      if (node.tab && node.available) {
        item.type = 'button';
        item.setAttribute('aria-label', '查看' + node.name + '：' + node.detail);
        item.addEventListener('click', () => selectTab(node.tab, true));
      }
      const labelNode = el('span', 'finding-trail-label');
      labelNode.append(icon(node.icon), el('span', null, node.name));
      item.append(labelNode, el('span', 'finding-trail-value', node.detail));
      if (node.meta) item.appendChild(el('span', 'finding-trail-meta', node.meta));
      li.appendChild(item);
      list.appendChild(li);
    });
    nav.appendChild(list);
    if (f.function || f.cwe) {
      const meta = el('div', 'finding-identifiers');
      if (f.function) meta.appendChild(el('span', 'mono', f.function + '()'));
      if (f.cwe) meta.appendChild(el('span', 'mono', f.cwe));
      nav.appendChild(meta);
    }
    return nav;
  }

  function tabKeydown(e) {
    const tabs = Array.from(document.querySelectorAll('.tab'));
    const btn = e.currentTarget;
    const idx = tabs.indexOf(btn);
    let next = -1;
    if (e.key === 'ArrowRight') next = (idx + 1) % tabs.length;
    else if (e.key === 'ArrowLeft') next = (idx - 1 + tabs.length) % tabs.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = tabs.length - 1;
    if (next >= 0) {
      e.preventDefault();
      selectTab(tabs[next].dataset.tab, true);
    }
  }

  function selectTab(name, focus) {
    state.activeTab = name;
    state.stageSig = null; // 主动切换不受签名守卫限制
    document.querySelectorAll('.tab').forEach((btn) => {
      const on = btn.dataset.tab === name;
      btn.setAttribute('aria-selected', on ? 'true' : 'false');
      btn.tabIndex = on ? 0 : -1;
      if (focus && on) btn.focus();
    });
    ['evidence', 'patch', 'tests'].forEach((t) => {
      const pane = $('#pane-' + t);
      if (pane) pane.hidden = t !== name;
    });
  }

  function paneSection(pane, h) {
    const s = stageSec(h);
    pane.appendChild(s);
    return s;
  }

  function renderPaneEvidence(pane, f) {
    pane.replaceChildren();
    const evd = f.evidence || {};
    if (evd.snippet) {
      const s = paneSection(pane, '源码片段');
      const code = el('div', 'code');
      String(evd.snippet).split('\n').forEach((ln, i) => {
        const row = el('div', 'cl');
        row.appendChild(el('span', 'ln', String((f.line_start != null ? f.line_start : 1) + i)));
        row.appendChild(el('span', 'lc', ln));
        code.appendChild(row);
      });
      s.appendChild(code);
      if (evd.source_sha256) s.appendChild(el('p', 'sha', '基线文件 SHA-256：' + evd.source_sha256));
    }
    if (Array.isArray(evd.flow) && evd.flow.length) {
      const s = paneSection(pane, '数据流');
      const ol = el('ol', 'flow');
      evd.flow.forEach((step, i) => {
        const li = el('li');
        li.appendChild(stamp('E' + (i + 1)));
        li.appendChild(el('span', 'flow-txt', step));
        ol.appendChild(li);
      });
      s.appendChild(ol);
    }
    if (evd.explanation) {
      paneSection(pane, '成因说明').appendChild(el('p', 'body', evd.explanation));
    }
    if (f.agent_assessment) {
      paneSection(pane, '智能体评估').appendChild(el('p', 'body', f.agent_assessment));
    }
    if (!pane.childNodes.length) pane.appendChild(el('p', 'empty', '报告中未包含该发现的源码证据内容。'));
  }

  function renderPanePatch(pane, f) {
    pane.replaceChildren();
    const rem = f.remediation || {};
    if (findingEvidenceModel(f).find(node => node.tab === 'patch').available) pane.appendChild(patchSection('关联文件的完整差异', rem.patch));
    if (rem.summary) paneSection(pane, '修复方案').appendChild(el('p', 'body', rem.summary));
    if (rem.rationale && !rem.rationale.startsWith('Agent-authored remediation;')) paneSection(pane, '依据').appendChild(el('p', 'body', rem.rationale));
    if (Array.isArray(rem.changed_files) && rem.changed_files.length) {
      const s = paneSection(pane, rem.disposition && !rem.applied ? '处置记录关联的文件' : '变更文件');
      const list = el('div', 'filelist');
      rem.changed_files.forEach((p) => list.appendChild(el('code', null, p)));
      s.appendChild(list);
    }
    if (Array.isArray(rem.limitations) && rem.limitations.length) {
      const s = paneSection(pane, '方案局限');
      const ul = el('ul', 'ssec');
      ul.style.paddingLeft = '18px';
      rem.limitations.forEach((t) => ul.appendChild(el('li', null, t)));
      s.appendChild(ul);
    }
    if (!pane.childNodes.length) pane.appendChild(el('p', 'empty', '报告中未包含该发现的修复方案。'));
  }

  function renderPaneTests(pane, f) {
    pane.replaceChildren();
    if (Array.isArray(f.tests) && f.tests.length) {
      const s = paneSection(pane, '前后对照');
      const scroll = el('div', 'table-scroll');
      const table = el('table', 'tests');
      const thead = el('thead');
      const htr = el('tr');
      ['检查项', '类型', '修复前', '修复后'].forEach((h) => htr.appendChild(el('th', null, h)));
      thead.appendChild(htr);
      table.appendChild(thead);
      const tbody = el('tbody');
      f.tests.forEach((t) => {
        const tr = el('tr');
        const tdN = el('td', 't-name', t.name || '');
        if (t.name) tdN.title = t.name;
        tr.appendChild(tdN);
        tr.appendChild(el('td', 't-kind', label(kindLabel, t.kind)));
        tr.appendChild(tdTest(t.before));
        tr.appendChild(tdTest(t.after));
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      scroll.appendChild(table);
      s.appendChild(scroll);

      const withDetails = f.tests.filter((t) => t.details);
      if (withDetails.length) {
        const ds = paneSection(pane, '观测记录');
        const box = el('div', 'ssec');
        withDetails.forEach((t, i) => {
          const d = el('p', 'body');
          d.appendChild(stamp('T' + (i + 1)));
          d.appendChild(document.createTextNode(' ' + t.details));
          box.appendChild(d);
        });
        ds.appendChild(box);
      }
    } else {
      pane.appendChild(el('p', 'empty', '报告中未包含该发现的验证测试记录。'));
    }
    if (Array.isArray(f.limitations) && f.limitations.length) {
      const s = paneSection(pane, '本项局限');
      const ul = el('ul');
      ul.style.paddingLeft = '18px';
      f.limitations.forEach((t) => ul.appendChild(el('li', null, t)));
      s.appendChild(ul);
    }
  }

  function tdTest(v) {
    const td = el('td');
    if (v == null) { td.appendChild(chip('—', 'off')); return td; }
    td.appendChild(chip(label(testLabel, v), v));
    return td;
  }

  /* ---------- 验收详情（宿主侧确定性执行） ---------- */

  function renderAcceptanceView(body) {
    body.replaceChildren();
    const panel = el('div', 'panel');
    body.appendChild(panel);
    stageNavBar(panel, { steps: true });

    const head = el('div', 'pn-head');
    const title = el('div', 'pn-title');
    const line1 = el('div', 'chips-row');
    line1.appendChild(stamp('宿主', true));
    title.appendChild(line1);
    title.appendChild(el('h2', 'pn-h', '宿主独立验收'));
    title.appendChild(el('p', 'pn-sub', '宿主侧确定性执行，与智能体及独立审查相互隔离。'));
    head.appendChild(title);
    panel.appendChild(head);

    const run = state.run;
    const r = report();
    const ind = r && r.independent;
    const ver = r && r.verification;
    const hasData = !!(ind && (ind.before || ind.after)) || !!ver;

    if (!run) {
      panel.appendChild(el('p', 'empty', '尚未运行。'));
      return;
    }

    // 结论 chips
    const row = el('div', 'dock-verdict');
    if (busy()) {
      row.appendChild(el('span', 'dv-label', '运行'));
      row.appendChild(chip('执行中', 'run'));
    } else {
      const outcome = run.status === 'failed' ? 'failed' : r && r.outcome;
      row.appendChild(el('span', 'dv-label', '结论'));
      if (outcome) row.appendChild(chip(label(outcomeLabel, outcome), outcomeChip[outcome] || ''));
      else row.appendChild(chip(run.status === 'failed' ? '运行失败' : label(runStatusLabel, run.status), run.status === 'failed' ? 'bad' : 'off'));
      if (ver && ver.status != null) {
        row.appendChild(el('span', 'dv-label', '独立验证'));
        let t = label(verifyLabel, ver.status);
        if (ver.checks_total != null) t += ' ' + (ver.checks_passed == null ? '—' : ver.checks_passed) + '/' + ver.checks_total;
        const passed = ver.status === 'passed' && Number(ver.checks_total) > 0 && Number(ver.checks_total) === Number(ver.checks_passed);
        row.appendChild(chip(t, passed ? 'ok' : ver.status === 'failed' ? 'bad' : 'off'));
      }
      if (ver && ver.final_regression) {
        row.appendChild(el('span', 'dv-label', '快照内回归'));
        const fr = ver.final_regression;
        const passed = fr.status === 'passed' && !fr.stale;
        row.appendChild(chip(label(verifyLabel, fr.status) + (fr.stale ? '（结果已过期）' : ''), fr.stale ? 'warn' : passed ? 'ok' : ['failed', 'error'].includes(fr.status) ? 'bad' : 'off'));
      }
      if (ver && ver.original_tests_unchanged != null) {
        row.appendChild(el('span', 'dv-label', '原有用例'));
        row.appendChild(chip(ver.original_tests_unchanged ? '未被修改' : '被修改', ver.original_tests_unchanged ? 'ok' : 'bad'));
      }
    }
    panel.appendChild(row);

    if (!hasData) {
      panel.appendChild(el('p', 'empty', busy() ? '等待宿主执行独立验收。' : '尚无验收记录。'));
      return;
    }

    const gate = gateInfo();
    const waitingAfter = gate.waiting;
    panel.appendChild(acceptanceComparison(ind && ind.before, ind && ind.after, waitingAfter));
    const logs = el('div', 'acceptance-logs');
    logs.append(acceptanceLog('修复前', ind && ind.before, false), acceptanceLog('修复后', ind && ind.after, waitingAfter));
    panel.appendChild(logs);

    // 完整回归（宿主执行）
    const fr = ver && ver.final_regression;
    if (fr) {
      const det = el('details', 'acc-log');
      det.dataset.log = 'host-final-regression';
      det.open = state.openLogs.has(det.dataset.log);
      det.appendChild(el('summary', null, '快照内 Python 回归输出（宿主）'));
      if (fr.command) {
        det.appendChild(rcChip(fr.command.returncode));
        if (fr.command.stdout) det.appendChild(outBlock(null, fr.command.stdout));
        if (fr.command.stderr) det.appendChild(outBlock(null, fr.command.stderr, 'stderr'));
      }
      if(fr.project_command){const project=el('details','acc-log');project.appendChild(el('summary',null,'项目原有测试输出（宿主）'));project.appendChild(el('p','mono',fr.project_command.runtime+' '+fr.project_command.arguments.join(' ')));project.appendChild(rcChip(fr.project_command.returncode));if(fr.project_command.stdout)project.appendChild(outBlock(null,fr.project_command.stdout));if(fr.project_command.stderr)project.appendChild(outBlock(null,fr.project_command.stderr,'stderr'));panel.appendChild(project);}
      if (fr.error) det.appendChild(outBlock(null, fr.error, 'stderr'));
      if (fr.command || fr.error || fr.python_status !== 'not_applicable') panel.appendChild(det);
    }
  }

  /* ---------- 证据组件模型：标识配对与结果归一化，不依赖当前案例或 DOM ---------- */

  const CHECK_NAME_LABELS = { normal: '正常查询', quoted_name: '姓名含引号', unicode: '中文姓名', missing: '无匹配结果', injection_rejected: '注入载荷防护', empty: '空输入' };

  function resultState(value) {
    if (value === true || value === 'pass' || value === 'passed') return { kind: 'pass', text: '通过' };
    if (value === false || value === 'fail' || value === 'failed') return { kind: 'fail', text: '未通过' };
    const labels = { needs_review: '需人工复核', not_applicable: '不适用', not_run: '未执行', running: '执行中', skipped: '跳过', skip: '跳过', error: '错误', stale: '已过期' };
    return { kind: value === 'error' || value === 'stale' ? 'warn' : 'off', text: value == null || value === '' ? '未记录' : label(labels, value) };
  }

  function checkResult(check) {
    if (!check || typeof check !== 'object') return resultState(null);
    return resultState(typeof check.passed === 'boolean' ? check.passed : check.status);
  }

  function checkName(check) {
    const raw = check && typeof check === 'object' ? check.name || check.title || check.id : check;
    const name = raw == null || raw === '' ? '未命名检查' : String(raw);
    const callable = name.match(/^([^\s()]+)\s+\([^()]+\)$/);
    return Object.prototype.hasOwnProperty.call(CHECK_NAME_LABELS, name) ? CHECK_NAME_LABELS[name] : callable ? callable[1] : name;
  }

  function comparisonRows(before, after) {
    const entries = (data, side) => (data && data.status !== 'not_run' && Array.isArray(data.checks) ? data.checks : []).map((check, index) => {
      const obj = check && typeof check === 'object' ? check : null;
      const id = obj && obj.id != null && obj.id !== '' ? ['id', String(obj.id)] : null;
      const name = obj ? obj.name || obj.title : check;
      const key = id || (name != null && name !== '' ? ['name', String(name), obj && obj.kind || ''] : null);
      return { check, side, index, key: key && JSON.stringify(key) };
    });
    const left = entries(before, 'before'), right = entries(after, 'after');
    const groups = new Map();
    [...left, ...right].forEach(entry => {
      if (!entry.key) return;
      if (!groups.has(entry.key)) groups.set(entry.key, { before: [], after: [] });
      groups.get(entry.key)[entry.side].push(entry);
    });
    const paired = new Set();
    const rows = [];
    const append = entry => {
      const group = entry.key && groups.get(entry.key);
      const ambiguous = !!group && (group.before.length > 1 || group.after.length > 1);
      if (group && !ambiguous) {
        if (paired.has(entry.key)) return;
        paired.add(entry.key);
        rows.push({ before: group.before[0] && group.before[0].check, after: group.after[0] && group.after[0].check, name: checkName(entry.check), kind: entry.check && entry.check.kind, note: '' });
      } else {
        rows.push({ [entry.side]: entry.check, name: checkName(entry.check), kind: entry.check && entry.check.kind, note: ambiguous ? '重名记录 · ' + (entry.side === 'before' ? '修复前' : '修复后') : '缺少检查标识 · ' + (entry.side === 'before' ? '修复前' : '修复后') });
      }
    };
    left.forEach(append);
    right.forEach(append);
    return rows;
  }

  /* 结果同时用图形和短标签表达；缺失值不着色为通过或失败。 */
  function resultMark(result) {
    const mark = el('span', 'evidence-result is-' + result.kind);
    mark.append(icon(result.kind === 'pass' ? 'check' : result.kind === 'fail' ? 'failx' : 'dot'), el('span', null, result.text));
    return mark;
  }

  function acceptanceComparison(before, after, waitingAfter) {
    const section = el('section', 'acceptance-comparison');
    const table = el('table', 'acceptance-table');
    table.appendChild(el('caption', null, '验收前后对照'));
    const thead = el('thead');
    const header = el('tr');
    const name = el('th', null, '检查项');
    name.scope = 'col';
    header.appendChild(name);
    [['修复前', before, false], ['修复后', after, waitingAfter]].forEach(([text, data, waiting]) => {
      const th = el('th');
      th.scope = 'col';
      th.appendChild(el('span', 'comparison-label', text));
      const score = data && data.status !== 'not_run' && (data.checks_passed != null || data.checks_total != null) ? (data.checks_passed == null ? '—' : data.checks_passed) + '/' + (data.checks_total == null ? '—' : data.checks_total) : '—';
      th.appendChild(el('span', 'comparison-score mono', score));
      if (!data || data.status === 'not_run') th.appendChild(el('span', 'comparison-unavailable', waiting ? '待执行' : data ? '未执行' : '未记录'));
      header.appendChild(th);
    });
    thead.appendChild(header);
    table.appendChild(thead);
    const tbody = el('tbody');
    const rows = comparisonRows(before, after);
    rows.forEach(row => {
      const tr = el('tr');
      const th = el('th');
      th.scope = 'row';
      th.appendChild(el('span', 'comparison-name', row.name));
      if (row.kind) th.appendChild(el('span', 'comparison-kind', label(kindLabel, row.kind)));
      if (row.note) th.appendChild(el('span', 'comparison-note', row.note));
      tr.appendChild(th);
      [['before', before, false], ['after', after, waitingAfter]].forEach(([side, data, waiting]) => {
        const td = el('td');
        const present = Object.prototype.hasOwnProperty.call(row, side) && row[side] != null;
        const result = present ? checkResult(row[side]) : { kind: 'off', text: waiting ? '待执行' : data && data.status === 'not_run' ? '未执行' : '未记录' };
        td.appendChild(resultMark(result));
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    if (!rows.length) {
      const tr = el('tr'), td = el('td', 'comparison-empty', '未提供逐项检查记录。');
      td.colSpan = 3;
      tr.appendChild(td);
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    section.appendChild(table);
    return section;
  }

  function acceptanceLog(titleText, data, waiting) {
    const det = el('details', 'acc-log');
    det.dataset.log = titleText;
    det.open = state.openLogs.has(titleText);
    const summary = el('summary', null, titleText + '原始输出');
    const command = data && (data.command || data);
    if (command && command.returncode != null) summary.appendChild(rcChip(command.returncode));
    det.appendChild(summary);
    if (!data || data.status === 'not_run') det.appendChild(el('p', 'empty', waiting ? '等待执行独立验收。' : data ? '未执行。' : '未提供验收记录。'));
    else {
      if (command.stdout) det.appendChild(outBlock(null, command.stdout));
      if (command.stderr) det.appendChild(outBlock(null, command.stderr, 'stderr'));
      if (data.error) det.appendChild(outBlock(null, data.error, 'stderr'));
      if (!command.stdout && !command.stderr && !data.error) det.appendChild(el('p', 'empty', '无输出记录。'));
    }
    return det;
  }

  function rcChip(rc) {
    if (rc == null) return chip('返回码 —', 'off');
    return rc === 0 ? chip('返回码 0', 'ink') : chip('返回码 ' + String(rc), 'bad');
  }

  function redactDisplayPaths(value) {
    if (!value) return value;
    return String(value)
      .replace(/\/Volumes\/[^/\s"'<>]+\/(?:[^\s"'<>]*?\/)?(?:workspace|worktree)\//g, '<workspace>/')
      .replace(/\/Volumes\/[^/\s"'<>]+\/projects\/clauseguard\//g, '<project>/')
      .replace(/\/Volumes\/[^/\s"'<>]+\/[^\s"'<>]*?\/(?:outputs|runs)\/[^/\s"'<>]+\//g, '<run>/')
      .replace(/\/Users\/[^/\s"'<>]+\//g, '<user>/');
  }

  function outBlock(labelText, text, tag) {
    const wrap = el('div', 'out-block');
    if (labelText) {
      const lab = el('div', 'out-label');
      lab.appendChild(el('span', 'lbl', labelText));
      wrap.appendChild(lab);
    }
    const clean = text ? redactDisplayPaths(text) : '';
    const pre = el('pre', 'out-pre' + (clean ? '' : ' is-empty'), clean || '（空）');
    if (tag) pre.dataset.out = tag;
    wrap.appendChild(pre);
    return wrap;
  }

  // 折叠与验收日志的展开状态在轮询重渲染间保持
  document.addEventListener('toggle', (e) => {
    const t = e.target;
    if (!t || !t.classList || !t.isConnected) return;
    if (t.classList.contains('acc-log') && t.dataset.log) {
      if (t.open) state.openLogs.add(t.dataset.log);
      else state.openLogs.delete(t.dataset.log);
    }
    if (t.dataset && t.dataset.fold) {
      if (t.open) state.openFolds.add(t.dataset.fold);
      else state.openFolds.delete(t.dataset.fold);
    }
  }, true);

  /* ---------- 调用视图 ---------- */

  function renderCallView(body, c) {
    body.replaceChildren();
    const panel = el('div', 'panel');
    body.appendChild(panel);
    stageNavBar(panel, {});

    const head = el('div', 'pn-head');
    const title = el('div', 'pn-title');
    const line1 = el('div', 'chips-row');
    line1.appendChild(stamp('C' + String(c.seq).padStart(2, '0'), true));
    if (c.actor && c.actor !== 'host' && collab()) line1.appendChild(chip(roleLabel(c.actor), 'ink'));
    title.appendChild(line1);
    const sum = callSummary(c);
    title.appendChild(el('h2', 'pn-h', label(toolLabel, c.tool) || c.tool));
    if (sum) title.appendChild(el('p', 'pn-sub', sum));
    else if (c.title) title.appendChild(el('p', 'pn-sub', c.title));
    head.appendChild(title);

    const side = el('div', 'pn-side');
    if (c.time) side.appendChild(chip(fmtTime(c.time), 'off'));
    if (c.status === 'running') side.appendChild(chip('执行中', 'run'));
    else if (c.status === 'interrupted') side.appendChild(chip('中断 · 结果未知', 'warn'));
    else if (c.status === 'failed') side.appendChild(chip('未通过', 'bad'));
    else {
      const d = callDuration(c);
      if (d != null) side.appendChild(chip(fmtSec(d), 'off'));
      side.appendChild(chip('完成', 'off'));
    }
    head.appendChild(side);
    panel.appendChild(head);

    switch (c.tool) {
      case 'read_file': renderReadFile(panel, c); break;
      case 'list_files': renderListFiles(panel, c); break;
      case 'search_text': renderSearch(panel, c); break;
      case 'write_file': renderWriteFile(panel, c); break;
      case 'replace_text': renderReplace(panel, c); break;
      case 'run_command': renderCommand(panel, c); break;
      case 'record_finding': renderRecordFinding(panel, c); break;
      case 'read_baseline': renderReadFile(panel, c, '原始源码'); break;
      case 'read_evidence': renderReadEvidence(panel, c); break;
      case 'submit_review': renderSubmitReview(panel, c); break;
      case 'submit_report': renderSubmitReport(panel, c); break;
      default: renderGeneric(panel, c); break;
    }
  }

  function argsSection(args, keys) {
    const list = (typeof args === 'object' && args) || {};
    const shown = keys.filter((k) => list[k] != null && list[k] !== '');
    if (!shown.length) return null;
    const s = stageSec('参数');
    const dl = el('dl', 'arg-list');
    shown.forEach((k) => {
      const v = list[k];
      const row = el('div');
      row.appendChild(el('dt', null, k));
      row.appendChild(el('dd', null, typeof v === 'string' ? v : JSON.stringify(v)));
      dl.appendChild(row);
    });
    s.appendChild(dl);
    return s;
  }

  function codeSection(h, content, startLine) {
    const s = stageSec(h);
    const code = el('div', 'code');
    const lines = String(content).split('\n');
    const CAP = 500;
    const total = lines.length;
    const shown = lines.slice(0, CAP);
    const base = Math.max(1, Number(startLine) || 1);
    shown.forEach((ln, i) => {
      const row = el('div', 'cl');
      row.appendChild(el('span', 'ln', String(base + i)));
      row.appendChild(el('span', 'lc', ln));
      code.appendChild(row);
    });
    s.appendChild(code);
    if (total > CAP) s.appendChild(el('p', 'empty', '共 ' + total + ' 行，显示前 ' + CAP + ' 行。'));
    return s;
  }

  function patchSection(h, patch) {
    const s = stageSec(h);
    const box = el('div', 'patch');
    String(patch).split('\n').forEach((ln) => {
      const row = el('div', 'd-line');
      if (ln.startsWith('+++') || ln.startsWith('---') || ln.startsWith('diff ') || ln.startsWith('index ')) row.classList.add('d-h');
      else if (ln.startsWith('@@')) row.classList.add('d-m');
      else if (ln.startsWith('+')) row.classList.add('d-a');
      else if (ln.startsWith('-')) row.classList.add('d-d');
      row.appendChild(el('span', 'lc', ln));
      box.appendChild(row);
    });
    s.appendChild(box);
    return s;
  }

  function runningPlaceholder(body) {
    const s = stageSec(null);
    const call = state.view.type === 'call' ? findCall(state.view.key) : null;
    const running = busy() && call && call.status === 'running';
    s.appendChild(chip(running ? '执行中，返回尚未到达…' : '未记录工具返回', running ? 'run' : 'off'));
    body.appendChild(s);
  }

  function renderReadFile(body, c, titleText) {
    const a = (c.args && typeof c.args === 'object') ? c.args : {};
    const argsS = argsSection(c.args, ['path', 'offset', 'limit']);
    if (argsS) body.appendChild(argsS);
    if (!c.result) { runningPlaceholder(body); return; }
    const r = c.result;
    const content = Array.isArray(r.lines) ? r.lines.map(line => line.text).join('\n') : (r.content != null ? r.content : (typeof r === 'string' ? r : null));
    if (content != null) {
      const start = r.offset != null ? r.offset : a.offset;
      body.appendChild(codeSection(titleText || '文件内容', content, start));
      if (r.truncated) body.appendChild(el('p', 'empty', '（返回内容已被后端截断）'));
    } else {
      body.appendChild(jsonSection('返回', r));
    }
  }

  function renderReadEvidence(body, c) {
    const a = (c.args && typeof c.args === 'object') ? c.args : {};
    const argsS = argsSection(c.args, ['section', 'offset', 'limit']);
    if (argsS) {
      const zh = a.section != null ? label(evidenceSectionLabel, a.section) : '';
      if (zh) argsS.appendChild(el('p', 'empty', '证据段：' + zh));
      body.appendChild(argsS);
    }
    if (!c.result) { runningPlaceholder(body); return; }
    body.appendChild(jsonSection('交接证据内容', c.result));
  }

  function issueRow(fid, detail, roleId) {
    const fs = findings();
    const hit = fid ? fs.find((f) => f.id === fid) : null;
    let row;
    if (hit) {
      row = el('button', 'issue-row');
      row.type = 'button';
      const back = state.view.type === 'call' ? { ...state.view } : roleId ? { type: 'role', id: roleId } : null;
      row.addEventListener('click', () => selectFinding(fid, back));
      row.setAttribute('aria-label', '发现 ' + fid + '，点击查看详情');
    } else {
      row = el('div', 'issue-row');
    }
    row.appendChild(stamp(fid || '—'));
    row.appendChild(el('span', 'is-txt', detail || ''));
    return row;
  }

  function narrativeSections(container, nr, roleId) {
    if (!nr || typeof nr !== 'object') return;
    if (nr.summary) container.appendChild(el('p', 'body-text narrative-summary', nr.summary));
    if (nr.scope) {
      const s = stageSec('覆盖范围');
      s.appendChild(el('p', 'body-text', nr.scope));
      container.appendChild(s);
    }
    if (Array.isArray(nr.findings) && nr.findings.length) {
      const s = stageSec('发现解释（' + nr.findings.length + ' 项）');
      nr.findings.forEach((nf) => {
        s.appendChild(issueRow(nf && nf.finding_id, nf && nf.explanation, roleId));
      });
      container.appendChild(s);
    }
    if (Array.isArray(nr.limitations) && nr.limitations.length) {
      const s = stageSec('局限');
      const ul = el('ul', 'plain-list');
      nr.limitations.forEach((x) => ul.appendChild(el('li', null, String(x))));
      s.appendChild(ul);
      container.appendChild(s);
    }
  }

  function renderSubmitReview(body, c) {
    const argsS = argsSection(c.args, ['attempt']);
    if (argsS) body.appendChild(argsS);
    if (!c.result) { runningPlaceholder(body); return; }
    const r = (c.result && typeof c.result === 'object') ? c.result : {};
    if (r.decision == null && r.summary == null && !Array.isArray(r.issues)) {
      body.appendChild(jsonSection('返回', c.result));
      return;
    }
    const top = stageSec('审查结论');
    const chips = el('div', 'chips-row');
    if (r.decision != null) chips.appendChild(chip(label(reviewDecisionLabel, r.decision), r.decision === 'approve' ? 'ink' : 'warn'));
    if (r.attempt != null) chips.appendChild(chip('第 ' + r.attempt + ' 次审查', 'off'));
    if (chips.childElementCount) top.appendChild(chips);
    if (r.summary) top.appendChild(el('p', 'body-text', r.summary));
    body.appendChild(top);
    if (Array.isArray(r.issues) && r.issues.length) {
      const s = stageSec('意见（' + r.issues.length + ' 项）');
      r.issues.forEach((it) => {
        s.appendChild(issueRow(it && it.finding_id, it && it.detail, c.actor));
      });
      body.appendChild(s);
    }
  }

  function renderSubmitReport(body, c) {
    if (!c.result) { runningPlaceholder(body); return; }
    const r = (c.result && typeof c.result === 'object') ? c.result : {};
    if (r.submitted != null) {
      const top = stageSec('提交状态');
      const chips = el('div', 'chips-row');
      chips.appendChild(chip(r.submitted ? '已提交' : '未提交', r.submitted ? 'ink' : 'warn'));
      top.appendChild(chips);
      body.appendChild(top);
    }
    if (r.narrative) {
      narrativeSections(body, r.narrative, c.actor);
    } else {
      body.appendChild(jsonSection('返回', c.result));
    }
  }

  function extractFileList(result) {
    if (Array.isArray(result)) return result;
    if (result && typeof result === 'object') {
      if (Array.isArray(result.files)) return result.files;
      if (Array.isArray(result.paths)) return result.paths;
      if (Array.isArray(result.entries)) return result.entries;
    }
    return null;
  }

  function renderListFiles(body, c) {
    const argsS = argsSection(c.args, ['path']);
    if (argsS) body.appendChild(argsS);
    if (!c.result) { runningPlaceholder(body); return; }
    const list = extractFileList(c.result);
    if (list) {
      const s = stageSec('文件（' + list.length + ' 项）');
      const box = el('div', 'filelist');
      list.forEach((item) => {
        const path = item && typeof item === 'object' ? (item.path || item.name || JSON.stringify(item)) : String(item);
        box.appendChild(el('code', null, path));
      });
      s.appendChild(box);
      body.appendChild(s);
    } else {
      body.appendChild(jsonSection('返回', c.result));
    }
  }

  function renderSearch(body, c) {
    const argsS = argsSection(c.args, ['query', 'pattern', 'path']);
    if (argsS) body.appendChild(argsS);
    if (!c.result) { runningPlaceholder(body); return; }
    const matches = (c.result && typeof c.result === 'object' && Array.isArray(c.result.matches))
      ? c.result.matches
      : (Array.isArray(c.result) ? c.result : null);
    if (matches) {
      const s = stageSec('匹配（' + matches.length + ' 处）');
      const box = el('div', 'matches');
      matches.forEach((m) => {
        const row = el('div', 'match');
        if (m && typeof m === 'object') {
          const loc = [m.path || m.file, m.line].filter((x) => x != null).join(':');
          if (loc) row.appendChild(el('p', 'm-loc', loc));
          if (m.text != null) row.appendChild(el('p', 'm-txt', String(m.text)));
        } else {
          row.appendChild(el('p', 'm-txt', String(m)));
        }
        box.appendChild(row);
      });
      s.appendChild(box);
      body.appendChild(s);
    } else {
      body.appendChild(jsonSection('返回', c.result));
    }
  }

  function omitPatch(result) {
    if (!result || typeof result !== 'object' || Array.isArray(result)) return null;
    const rest = { ...result };
    delete rest.patch;
    return rest;
  }

  function renderWriteFile(body, c) {
    const a = (c.args && typeof c.args === 'object') ? c.args : {};
    if (a.path) {
      const s = stageSec('目标文件');
      const fl = el('div', 'filelist');
      fl.appendChild(el('code', null, a.path));
      s.appendChild(fl);
      body.appendChild(s);
    }
    if (!c.result) { runningPlaceholder(body); return; }
    if (c.result.patch) body.appendChild(patchSection('写入补丁', c.result.patch));
    if (a.content != null) body.appendChild(codeSection('新文件内容', a.content, 1));
    const rest = omitPatch(c.result);
    if (rest && Object.keys(rest).length) body.appendChild(jsonSection('返回', rest));
    if (!c.result.patch && a.content == null && !(rest && Object.keys(rest).length)) {
      body.appendChild(jsonSection('返回', c.result));
    }
  }

  function renderReplace(body, c) {
    const argsS = argsSection(c.args, ['path', 'old', 'old_text', 'new', 'new_text']);
    if (argsS) body.appendChild(argsS);
    if (!c.result) { runningPlaceholder(body); return; }
    if (c.result.patch) body.appendChild(patchSection('替换补丁', c.result.patch));
    const rest = omitPatch(c.result);
    if (rest && Object.keys(rest).length) body.appendChild(jsonSection('返回', rest));
  }

  function renderCommand(body, c) {
    const cmd = cmdString(c.args, c.result);
    const s = stageSec(null);
    const line = el('div', 'cmdline');
    if (cmd) {
      line.appendChild(el('span', 'prompt', '$ '));
      line.appendChild(document.createTextNode(cmd));
    } else {
      line.textContent = '（命令内容未提供）';
    }
    s.appendChild(line);
    body.appendChild(s);

    const chipsRow = el('div', 'meta-chips');
    chipsRow.appendChild(c.result && c.result.returncode != null
      ? rcChip(c.result.returncode)
      : chip(busy() && c.status === 'running' ? '执行中' : '返回码未提供', busy() && c.status === 'running' ? 'run' : 'off'));
    if (c.result && c.result.duration_s != null) chipsRow.appendChild(chip('时长 ' + fmtSec(c.result.duration_s), 'off'));
    if (c.result && c.result.timed_out) chipsRow.appendChild(chip('超时终止', 'bad'));
    if (c.result && c.result.truncated) chipsRow.appendChild(chip('输出已截断', 'warn'));
    body.appendChild(chipsRow);

    if (!c.result) { runningPlaceholder(body); return; }
    const out = c.result.stdout;
    const err = c.result.stderr;
    if (out) body.appendChild(outBlock('stdout', out));
    if (err) body.appendChild(outBlock('stderr', err));
    if (!out && !err && c.result.returncode != null) {
      body.appendChild(el('p', 'empty', '命令无输出。'));
    }
  }

  function renderRecordFinding(body, c) {
    if (!c.result) {
      if (c.args && typeof c.args === 'object') {
        const s = argsSection(c.args, Object.keys(c.args));
        if (s) body.appendChild(s);
      }
      runningPlaceholder(body);
      return;
    }
    const r = c.result && typeof c.result === 'object' ? c.result : {};
    const fid = r.finding_id || r.id || (c.args && typeof c.args === 'object' ? c.args.id : null);
    const f = fid != null ? findings().find((x) => x.id === fid) : null;
    if (f) {
      renderFindingBody(body, f);
      return;
    }
    if (c.args && typeof c.args === 'object') {
      const s = argsSection(c.args, Object.keys(c.args));
      if (s) body.appendChild(s);
    }
    body.appendChild(jsonSection('返回', c.result));
  }

  function renderGeneric(body, c) {
    if (c.args != null) body.appendChild(jsonSection('参数', c.args));
    if (c.result != null) body.appendChild(jsonSection('返回', c.result));
    else runningPlaceholder(body);
  }

  function jsonSection(h, data) {
    const s = stageSec(h);
    let text;
    if (typeof data === 'string') text = data;
    else {
      try { text = JSON.stringify(data, null, 2); } catch (_) { text = String(data); }
    }
    const clean = text ? redactDisplayPaths(text) : '';
    s.appendChild(el('pre', 'json-pre', clean || '（空）'));
    return s;
  }

  /* ---------- 总渲染 ---------- */

  function renderAll(force) {
    resetTick();
    if (state.config) renderEnv(state.config);
    syncRunControls();
    renderIdentity();
    renderFlowNav(!!force);
    renderStage(!!force);
    dispatchRenderEvent();
  }

  /* ---------- 启动 ---------- */

  function positionSettings() {
    const panel = $('#settingsPanel');
    if (panel.hidden) return;
    const anchor = $('#settingsBtn').getBoundingClientRect();
    const top = anchor.bottom + 10;
    panel.style.top = top + 'px';
    const maxRight = Math.max(16, window.innerWidth - panel.getBoundingClientRect().width - 16);
    panel.style.right = Math.min(maxRight, Math.max(16, window.innerWidth - anchor.right)) + 'px';
    panel.style.maxHeight = Math.max(80, window.innerHeight - top - 16) + 'px';
  }

  function openSettings() {
    const panel = $('#settingsPanel');
    panel.hidden = false;
    $('#settingsBtn').setAttribute('aria-expanded', 'true');
    positionSettings();
    $('#caseSelect').focus({ preventScroll: true });
  }

  function closeSettings(refocus = false) {
    const panel = $('#settingsPanel');
    panel.hidden = true;
    $('#settingsBtn').setAttribute('aria-expanded', 'false');
    if (refocus) $('#settingsBtn').focus({ preventScroll: true });
  }

  $('#settingsClose').addEventListener('click', () => closeSettings(true));
  window.addEventListener('resize', positionSettings);
  document.addEventListener('pointerdown', (e) => {
    const panel = $('#settingsPanel');
    if (!panel.hidden && !panel.contains(e.target) && !$('#settingsBtn').contains(e.target)) closeSettings();
  });

  $('#runBtn').addEventListener('click', openSetup);
  $('#prepareBtn').addEventListener('click', () => openPreparation());
  $('#historyBtn').addEventListener('click', () => openProjectHistory());
  $('#cancelBtn').addEventListener('click', cancelRun);

  $('#settingsBtn').addEventListener('click', () => {
    const panel = $('#settingsPanel');
    if (panel.hidden) openSettings();
    else closeSettings();
  });

  // 配置改变只影响「下一次运行」，屏幕上正在显示的运行身份不变
  $('#settingsPanel').addEventListener('change', (e) => {
    if (e.target.name === 'case' || e.target.name === 'mode') {
      syncRunControls();
      if (!state.run || state.view.type === 'setup') { renderIdentity(); renderEnv(state.config); renderStage(true); }
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (document.body.dataset.demoOpen === '1') return; // 演示舞台由 motion.js 处理
    const dl = document.querySelector('.dl-wrap .dl-menu');
    if (dl) { closeDlMenu(dl.closest('.dl-wrap'), true); e.preventDefault(); return; }
    const panel = $('#settingsPanel');
    if (panel && !panel.hidden) {
      closeSettings(true);
      e.preventDefault();
      return;
    }
    if (state.view && state.view.type === 'guide') {
        return;
    }
    if (state.view && !['overview', 'setup'].includes(state.view.type)) goOverview(true);
  });

  function boot() {
    const nav = $('#flowNav');
    nav.tabIndex = -1;
    renderIdentity();
    renderFlowNav(true);
    renderStage(true);

    // 供动效模块读取当前运行/报告，不改变状态
    window.CG_APP = {
      getRun: () => state.run,
      getReport: () => report()
    };

    $('#srStatus').textContent = '正在恢复工作台…';
    loadConfig().then(loadLatest).catch(() => { /* 已由各环节处理 */ }).finally(() => {
      state.initializing = false;
      renderAll(true);
      $('#app').inert = false;
      $('#app').setAttribute('aria-busy', 'false');
      $('#srStatus').textContent = '工作台已就绪';
    });
  }

  boot();
})();
