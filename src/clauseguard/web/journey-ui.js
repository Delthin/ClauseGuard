/* ClauseGuard 入口工作台与回放导览渲染器（setup / guide）。
   纯原生 DOM，无外部依赖；所有动态文本一律 createElement / textContent，
   innerHTML 仅用于本文件静态 SVG 图标常量。
   对外暴露 window.CG_JOURNEY_UI.render(root, model, actions)。 */
(function () {
  'use strict';

  const ICONS = {
    book: '<svg class="ic" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M8 3.5C6.3 2.4 4.2 2.2 2 2.7v9.5c2.2-.5 4.3-.3 6 .8m0-9.5c1.7-1.1 3.8-1.3 6-.8v9.5c-2.2-.5-4.3-.3-6 .8zm0 0V13" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></svg>',
    code: '<svg class="ic" viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M5 4L1.5 8 5 12m6-8l3.5 4-3.5 4M9 2.5l-2 11" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    clock: '<svg class="ic" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><circle cx="8" cy="8" r="5.7" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M8 5v3l2 1.4" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    shield: '<svg class="ic" viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M8 1.8l5 1.8v3.6c0 3.2-2.1 5.6-5 6.8-2.9-1.2-5-3.6-5-6.8V3.6z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/></svg>',
    check: '<svg class="ic" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    back: '<svg class="ic" viewBox="0 0 14 14" width="12" height="12" aria-hidden="true"><path d="M9.5 3.5L5.5 7l4 3.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    next: '<svg class="ic" viewBox="0 0 14 14" width="12" height="12" aria-hidden="true"><path d="M4.5 3.5L8.5 7l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    ext: '<svg class="ic" viewBox="0 0 14 14" width="12" height="12" aria-hidden="true"><path d="M6 3H3.5A1.5 1.5 0 002 4.5v6A1.5 1.5 0 003.5 12h6a1.5 1.5 0 001.5-1.5V8M8.5 2H12v3.5M12 2L7 7" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    inspect: '<svg class="ic" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><circle cx="6.6" cy="6.6" r="4.2" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M9.9 9.9l4 4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
    repair: '<svg class="ic" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M3 13l6.3-6.3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><rect x="8.1" y="1.7" width="5" height="5" rx="1.2" transform="rotate(45 10.6 4.2)" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/></svg>',
    review: '<svg class="ic" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M1.7 8C3.2 5.5 5.4 4.2 8 4.2c2.6 0 4.8 1.3 6.3 3.8C12.8 10.5 10.6 11.8 8 11.8 5.4 11.8 3.2 10.5 1.7 8z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><circle cx="8" cy="8" r="1.8" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>',
    report: '<svg class="ic" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M4.3 1.8h4.8l3.5 3.4v9H4.3z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><path d="M9.1 1.8v3.4h3.5M6.4 8.7h3.9M6.4 11h2.6" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    dl: '<svg class="ic" viewBox="0 0 14 14" width="12" height="12" aria-hidden="true"><path d="M7 2v7M4 6.5L7 9.5l3-3M3 12h8" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    failx: '<svg class="ic" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M4.7 4.7l6.6 6.6m0-6.6l-6.6 6.6" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/></svg>',
    dot: '<svg class="ic" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><circle cx="8" cy="8" r="2.5" fill="currentColor"/></svg>',
    play: '<svg class="ic" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M5.2 3.4v9.2L12.6 8z" fill="currentColor" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/></svg>',
    pauseIc: '<svg class="ic" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M5.2 3.4v9.2M10.8 3.4v9.2" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>',
    bolt: '<svg class="ic" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M9 1.5L3.6 9.2h3.2L6 14.5l5.4-7.7H8.2L9 1.5z" fill="currentColor"/></svg>',
  };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null && text !== '') n.textContent = text;
    return n;
  }

  function icon(name) {
    const s = el('span', 'ic-w');
    s.innerHTML = ICONS[name] || ICONS.dot;
    return s;
  }

  function call(fn) {
    const rest = Array.prototype.slice.call(arguments, 1);
    if (typeof fn === 'function') fn.apply(null, rest);
  }

  function link(cls, text, url) {
    if (typeof url !== 'string' || !/^https?:\/\//i.test(url)) return el('span', cls, text);
    const a = el('a', cls, text);
    a.href = url;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    return a;
  }

  function fmtClock(v) {
    const s = Math.max(0, Math.round(Number(v) || 0));
    return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
  }

  function roleIcon(role) {
    const r = String(role || '').toLowerCase();
    if (r === 'host') return 'shield';
    if (r.indexOf('inspect') >= 0 || r.indexOf('检查') >= 0) return 'inspect';
    if (r.indexOf('repair') >= 0 || r.indexOf('修复') >= 0) return 'repair';
    if (r.indexOf('review') >= 0 || r.indexOf('审查') >= 0) return 'review';
    if (r.indexOf('report') >= 0 || r.indexOf('narrat') >= 0 || r.indexOf('报告') >= 0) return 'report';
    return 'dot';
  }

  function statusLabel(s) {
    if (s === 'completed') return '已完成';
    if (s === 'failed') return '失败';
    return s || '—';
  }

  function render(root, model, actions) {
    if (!root) return;
    root.replaceChildren();
    if (!model || !model.screen) return;
    actions = actions || {};
    const wrap = el('div', 'journey journey-screen journey-' + model.screen);
    root.appendChild(wrap);
    if (model.screen === 'guide') renderGuide(wrap, model, actions);
    else renderSetup(wrap, model, actions);
    const rail = wrap.querySelector('.journey-rail');
    const current = rail && rail.querySelector('.is-current');
    if (current) {
      const offset = current.getBoundingClientRect().left - rail.getBoundingClientRect().left + rail.scrollLeft;
      rail.scrollLeft = offset - Math.max(0, (rail.clientWidth - current.offsetWidth) / 2);
    }
  }

  /* ---------- setup：案例卡片矩阵 + 依据规范 + 五站协作流 + 启动 ---------- */

  function renderSetup(wrap, model, actions) {
    const head = el('header', 'journey-head');
    const headText = el('div', 'journey-head-text');
    headText.appendChild(el('h2', 'journey-title', '上传法规文档，对照代码仓库审查'));
    headText.appendChild(el('p', 'journey-lead', '从“新项目与条款”接入本地 Git 仓库并选择原文，或回放已保存的审查。'));
    head.appendChild(headText);
    wrap.appendChild(head);

    if (model.loading) {
      const ld = el('p', 'journey-loading');
      ld.appendChild(icon('clock'));
      ld.appendChild(el('span', null, '正在读取项目配置与可用记录…'));
      wrap.appendChild(ld);
      return;
    }

    if (model.error) {
      const eb = el('div', 'journey-error');
      eb.setAttribute('role', 'alert');
      eb.appendChild(icon('failx'));
      eb.appendChild(el('span', null, model.error));
      wrap.appendChild(eb);
    }

    const notices = Array.isArray(model.recoveryNotices) ? model.recoveryNotices : [];
    if (notices.length) {
      const details = el('details', 'journey-recovery');
      details.appendChild(el('summary', null, notices.length + ' 条历史记录恢复提示'));
      const list = el('ul');
      notices.forEach(notice => {
        const item = el('li');
        item.appendChild(el('p', null, notice.name + '：' + notice.message));
        if (notice.kind === 'run') { list.appendChild(item); return; }
        const button = el('button', 'btn-ghost', notice.can_confirm ? '重新核对范围' : '重新准备输入');
        button.type = 'button';
        button.disabled = !!model.locked;
        button.addEventListener('click', () => notice.can_confirm
          ? call(actions.onCaseChange, notice.id) : call(actions.onPrepare));
        item.appendChild(button);
        list.appendChild(item);
      });
      details.appendChild(list);
      wrap.appendChild(details);
    }

    wrap.appendChild(buildCaseGrid(model, actions));
    if (model.pairedPanel) wrap.appendChild(model.pairedPanel);

    const grid = el('div', 'journey-setup-grid');
    grid.appendChild(buildRepoSummary(model));
    grid.appendChild(buildStandardField(model));
    wrap.appendChild(grid);

    wrap.appendChild(buildArchitectureStrip());
    wrap.appendChild(buildModes(model, actions));
    wrap.appendChild(buildStart(model, actions));

    if (model.savedRun) wrap.appendChild(buildSaved(model, actions));
  }

  function buildCaseGrid(model, actions) {
    const sec = el('section', 'journey-cases-sec');
    const bar = el('div', 'journey-sec-bar');
    bar.appendChild(el('h3', 'journey-label', '法规与企业规则'));
    bar.appendChild(el('p', 'journey-field-hint', '选择示例，查看条款、出错代码、修复补丁与独立复核结果。'));
    sec.appendChild(bar);

    const cases = Array.isArray(model.cases) ? model.cases : [];
    const grid = el('div', 'journey-case-grid');
    grid.setAttribute('role', 'group');
    grid.setAttribute('aria-label', '选择审查案例');

    if (!cases.length) {
      sec.appendChild(el('p', 'journey-note', '暂无可用案例或项目，请点击顶栏“新项目与条款”导入。'));
      return sec;
    }

    const briefs = new Map([
      ['input-45cc2a8593dd4b44', '按财政部规范核对数据库写入：手工改不了的已记账凭证，订单同步还能改吗？'],
      ['input-8590451a6b564e2d', '读欧盟第 261/2004 号条例第 7 条，核对改签后的赔偿金额和支付方式。'],
      ['input-628ce41172804b4f', '换成企业示例规程，检查开票代码是否扣除了客户已付的 3,000 欧元。']
    ]);
    const archive = el('div', 'journey-case-grid');
    const history = el('details', 'journey-library');
    history.appendChild(el('summary', null, '更多案例与自有项目'));
    const order = Array.from(briefs.keys());
    const rank = c => briefs.has(c.id) ? order.indexOf(c.id) : briefs.size;
    [...cases].sort((a, b) => rank(a) - rank(b)).forEach(c => {
      const selected = c.id === model.caseId;
      const card = el('button', 'journey-case-card' + (selected ? ' is-selected' : ''));
      card.type = 'button';
      card.disabled = !!model.locked;
      card.setAttribute('aria-pressed', selected ? 'true' : 'false');
      card.addEventListener('click', () => call(actions.onCaseChange, c.id));

      const top = el('div', 'jc-top');
      top.appendChild(el('span', 'jc-name', c.name || c.id));
      const check = el('span', 'jc-check');
      check.setAttribute('aria-hidden', 'true');
      if (selected) check.appendChild(icon('check'));
      top.appendChild(check);
      card.appendChild(top);

      if (c.standardBadge) {
        card.appendChild(el('span', 'jc-std', c.standardBadge));
      }

      const summaryText = briefs.get(c.id) || c.recordedFindingTitle || c.description || c.sourceLabel || '';
      if (summaryText) {
        card.appendChild(el('p', 'jc-finding', summaryText));
      }

      const foot = el('div', 'jc-foot');
      const leftText = c.clauseCount ? c.clauseCount + ' 条版本化条款' : (c.sourceLabel || '已确认快照');
      foot.appendChild(el('span', null, leftText));
      const metric = el('span', 'jc-metric' + (c.replayAvailable ? '' : ' is-empty'));
      if (c.replayAvailable) {
        metric.textContent = c.recordedFindings != null ? '真实记录 · ' + c.recordedFindings + ' 项发现' : '可回放真实记录';
      } else {
        metric.textContent = '待首次实时审查';
      }
      foot.appendChild(metric);
      card.appendChild(foot);

      if (briefs.has(c.id)) grid.appendChild(card);
      else {
        archive.appendChild(card);
        if (selected) history.open = true;
      }
    });
    if (grid.childElementCount) sec.appendChild(grid);
    if (archive.childElementCount) {
      history.appendChild(archive);
      sec.appendChild(history);
    }
    const sources = el('p', 'journey-field-hint');
    const guide = el('a', null, '财政部规范 · 第 5 页');
    guide.href = 'samples/MOF-2024-12.pdf#page=5'; guide.target = '_blank'; guide.rel = 'noopener';
    const law = el('a', null, '欧盟公报 · 第 5 页');
    law.href = 'samples/CELEX-32004R0261-EN.pdf#page=5'; law.target = '_blank'; law.rel = 'noopener';
    const policy = el('a', null, '下载企业内规示例');
    policy.href = 'samples/internal-billing.md'; policy.download = 'internal-billing.md';
    sources.append('对照原文：', guide, '　', law, '　', policy);
    sec.appendChild(sources);
    return sec;
  }

  function buildRepoSummary(model) {
    const field = el('section', 'journey-field');
    field.appendChild(el('h3', 'journey-label', '当前选定仓库与任务边界'));

    const cases = Array.isArray(model.cases) ? model.cases : [];
    const cur = cases.find(c => c.id === model.caseId) || cases[0] || null;
    const card = el('div', 'journey-repo-card');

    if (cur) {
      if (cur.sourceLabel) card.appendChild(el('code', 'journey-case-source', cur.sourceLabel));
      if (cur.description) card.appendChild(el('p', 'journey-case-desc', cur.description));
      if (cur.task) {
        const q = el('div', 'journey-task-quote');
        q.appendChild(el('span', 'journey-task-label', '本轮审查任务'));
        q.appendChild(el('p', 'journey-task-text', cur.task));
        card.appendChild(q);
      }
      const rl = el('p', 'journey-case-replay' + (cur.replayAvailable ? ' is-on' : ''));
      rl.appendChild(icon('clock'));
      rl.appendChild(el('span', null, cur.replayAvailable
        ? '已保存完整真实运行记录' + (cur.recordedFindings != null ? ' · 检出 ' + cur.recordedFindings + ' 项发现，免密钥即可回放全部证据' : '，免密钥可回放')
        : '尚无已保存记录，需配置模型服务运行实时审查'));
      card.appendChild(rl);
    } else {
      card.appendChild(el('p', 'journey-note', '未选定仓库。'));
    }

    field.appendChild(card);
    return field;
  }

  function buildStandardField(model) {
    const field = el('section', 'journey-field');
    field.appendChild(el('h3', 'journey-label', '版本化参考标准（只读依据）'));

    const std = model.standard || {};
    const box = el('div', 'journey-standard');

    const head = el('div', 'journey-standard-head');
    head.appendChild(el('strong', 'journey-standard-name', std.name || '未配置标准'));
    if (std.version) head.appendChild(el('span', 'journey-standard-version', std.version));
    if (std.source_url) {
      const a = link('journey-standard-link', '标准原文出处', std.source_url);
      a.appendChild(icon('ext'));
      head.appendChild(a);
    }
    box.appendChild(head);

    const reqs = Array.isArray(std.requirements) ? std.requirements : [];
    const rows = reqs.length > 3 ? el('details', 'journey-doc-list') : box;
    if (rows !== box) {
      rows.appendChild(el('summary', null, '已选 ' + reqs.length + ' 项自动规则'));
      box.appendChild(rows);
    }
    for (const r of reqs) {
      const row = el('div', 'journey-standard-row');
      row.appendChild(el('code', 'journey-standard-id', r.id || ''));
      const body = el('div', 'journey-standard-body');
      if (r.title) body.appendChild(el('strong', 'journey-standard-title', r.title));
      if (r.summary_zh) body.appendChild(el('p', 'journey-standard-desc', r.summary_zh));
      if (r.source_url) body.appendChild(link('journey-standard-src', '条款原文', r.source_url));
      row.appendChild(body);
      rows.appendChild(row);
    }

    if (std.document && Array.isArray(std.document.requirements)) {
      const doc = el('details', 'journey-doc-list');
      doc.open = std.document.requirements.length <= 6;
      doc.appendChild(el('summary', null, '审查条款 · ' + std.document.requirements.length + ' 项'));
      std.document.requirements.forEach(item => {
        doc.appendChild(el('p', 'journey-doc-item', item.title || item.id || ''));
      });
      box.appendChild(doc);
    }

    if (!reqs.length && !(std.document && std.document.requirements && std.document.requirements.length)) {
      box.appendChild(el('p', 'journey-note', '未配置具体条款。'));
    }

    if (std.legal_context) {
      const legal = std.legal_context;
      box.appendChild(el('strong', 'journey-standard-title', '法规场景 · ' + legal.name + ' · ' + legal.article_id));
      box.appendChild(el('p', 'journey-standard-desc', legal.scenario));
      box.appendChild(link('journey-standard-src', '官方法条原文', legal.source_url));
    }

    field.appendChild(box);
    return field;
  }

  function buildArchitectureStrip() {
    const wrap = el('section', 'journey-arch');
    const head = el('div', 'journey-arch-head');
    head.appendChild(el('h3', 'journey-arch-title', '四角色隔离协作与宿主验收链路'));
    head.appendChild(el('span', 'journey-arch-sub', '基于 openJiuwen 独立会话 · 仅修复角色可写入独立副本 · 宿主与模型推理分离'));
    wrap.appendChild(head);

    const stations = [
      { icon: 'inspect', title: '1. 检查 Agent', perm: '只读源码与条款原文，记录位置依据与缺失证据', cls: '' },
      { icon: 'repair', title: '2. 修复 Agent', perm: '唯一写权限，修改隔离副本并执行已确认自测', cls: 'is-write' },
      { icon: 'shield', title: '宿主确定性验收', perm: '独立校验文件完整性与回归测试，固定事实指纹', cls: 'is-gate' },
      { icon: 'review', title: '3. 独立审查 Agent', perm: '只读对比原始与修改后源码，可打回重修一次', cls: '' },
      { icon: 'report', title: '4. 报告 Agent', perm: '严格引用已有证据 ID，输出 HTML / JSON / patch', cls: '' },
    ];

    const chain = el('div', 'journey-chain');
    stations.forEach(st => {
      const card = el('div', 'journey-station' + (st.cls ? ' ' + st.cls : ''));
      const top = el('div', 'js-top');
      top.appendChild(icon(st.icon));
      top.appendChild(el('span', null, st.title));
      card.appendChild(top);
      card.appendChild(el('p', 'js-perm', st.perm));
      chain.appendChild(card);
    });

    wrap.appendChild(chain);
    return wrap;
  }

  function buildModes(model, actions) {
    const fieldset = el('fieldset', 'journey-modes');
    fieldset.appendChild(el('legend', 'journey-label', '选择执行模式'));

    const modes = Array.isArray(model.modes) ? model.modes : [];
    const list = el('div', 'journey-mode-list');
    for (const m of modes) {
      const id = m.id || '';
      const inputId = 'journeyMode' + id.charAt(0).toUpperCase() + id.slice(1);
      const opt = el('label', 'journey-mode-opt' +
        (id === model.mode ? ' is-selected' : '') +
        (m.available === false ? ' is-off' : ''));
      opt.htmlFor = inputId;

      const input = document.createElement('input');
      input.type = 'radio';
      input.name = 'journey-mode';
      input.value = id;
      input.id = inputId;
      input.checked = id === model.mode;
      if (m.available === false || model.locked) input.disabled = true;
      input.addEventListener('change', () => call(actions.onModeChange, id));
      opt.appendChild(input);

      const name = el('span', 'journey-mode-name');
      name.appendChild(icon(id === 'replay' ? 'clock' : (id === 'live' ? 'bolt' : 'dot')));
      name.appendChild(el('span', null, m.label || id));
      opt.appendChild(name);

      if (m.note) opt.appendChild(el('span', 'journey-mode-note', m.note));
      list.appendChild(opt);
    }
    fieldset.appendChild(list);
    return fieldset;
  }

  function buildStart(model, actions) {
    const row = el('div', 'journey-start');

    const btn = el('button', 'journey-start-btn' + (model.creating ? ' is-creating' : ''));
    btn.type = 'button';
    btn.id = 'journeyStartBtn';
    btn.textContent = model.startLabel || '开始运行';
    btn.disabled = !model.canStart;
    if (model.creating) btn.setAttribute('aria-busy', 'true');
    btn.addEventListener('click', () => call(actions.onStart));
    row.appendChild(btn);

    if (model.startNote) row.appendChild(el('p', 'journey-start-note', model.startNote));
    return row;
  }

  function buildSaved(model, actions) {
    const run = model.savedRun;
    const row = el('div', 'journey-saved');
    row.appendChild(el('span', 'journey-saved-cap', '上次记录'));

    const txt = el('p', 'journey-saved-text');
    txt.appendChild(el('strong', null, run.label || '上次运行'));
    const modeTxt = run.mode === 'replay' ? '回放' : (run.mode === 'live' ? '实时' : (run.mode || ''));
    txt.appendChild(el('span', null, ' · ' + modeTxt + ' · ' + statusLabel(run.status)));
    row.appendChild(txt);

    if (typeof actions.onOpenSaved === 'function') {
      const b = el('button', 'journey-ghost');
      b.type = 'button';
      b.id = 'journeySavedOpen';
      b.textContent = '继续查看上次工作台';
      b.addEventListener('click', () => call(actions.onOpenSaved));
      row.appendChild(b);
    }
    return row;
  }

  /* ---------- guide：已保存真实运行的分节点讲解 ---------- */

  function renderGuide(wrap, model, actions) {
    wrap.appendChild(buildRecordBand(model));

    const steps = Array.isArray(model.steps) ? model.steps : [];
    const idx = Number.isInteger(model.index) ? model.index : 0;

    if (steps.length) wrap.appendChild(buildRail(steps, idx, actions));
    wrap.appendChild(buildGuideHead(model, steps, idx));
    wrap.appendChild(buildControls(model, actions));

    const content = el('div', 'journey-content');
    if (model.content && model.content.nodeType === 1) {
      content.appendChild(model.content);
    }
    wrap.appendChild(content);
    wrap.appendChild(buildGuideFoot(model, actions));
  }

  function buildRecordBand(model) {
    const band = el('div', 'journey-record');
    band.appendChild(icon('clock'));
    if (model.recordLabel) band.appendChild(el('strong', null, model.recordLabel));
    if (model.recordNote) band.appendChild(el('span', 'journey-record-note', model.recordNote));
    return band;
  }

  function buildRail(steps, idx, actions) {
    const nav = el('nav', 'journey-rail');
    nav.setAttribute('aria-label', '导览段落');
    const ol = el('ol');
    steps.forEach((st, i) => {
      const li = el('li');
      const b = el('button', 'journey-milestone' +
        (i < idx ? ' is-done' : '') +
        (i === idx ? ' is-current' : ''));
      b.type = 'button';
      b.id = 'journeyStep' + i;
      if (i === idx) b.setAttribute('aria-current', 'step');
      b.appendChild(el('span', 'journey-milestone-no', String(i + 1).padStart(2, '0')));
      b.appendChild(el('span', 'journey-milestone-label', st && st.label ? st.label : '节点 ' + (i + 1)));
      b.addEventListener('click', () => call(actions.onSeek, i));
      li.appendChild(b);
      ol.appendChild(li);
    });
    nav.appendChild(ol);
    return nav;
  }

  function buildGuideHead(model) {
    const head = el('header', 'journey-guide-head');
    if (model.interrupted) head.appendChild(el('p', 'chip chip-warn', '原始任务中断'));
    if (model.title) head.appendChild(el('h2', 'journey-title', model.title));
    if (model.lead) head.appendChild(el('p', 'journey-lead', model.lead));

    if (model.actor && (model.actor.label || model.actor.role)) {
      const a = el('div', 'journey-actor');
      const badge = el('span', 'journey-actor-badge');
      badge.appendChild(icon(roleIcon(model.actor.role)));
      a.appendChild(badge);
      const txt = el('div', 'journey-actor-text');
      txt.appendChild(el('span', 'journey-actor-name', model.actor.label || model.actor.role));
      a.appendChild(txt);
      head.appendChild(a);
    }

    if (model.handoff && (model.handoff.from || model.handoff.to)) {
      head.appendChild(buildHandoff(model.handoff));
    }
    return head;
  }

  function buildHandoff(h) {
    const box = el('p', 'journey-handoff');
    if (h.from) box.appendChild(el('span', 'journey-handoff-node', h.from));
    box.appendChild(el('span', 'journey-handoff-arrow', '→'));
    if (h.to) box.appendChild(el('span', 'journey-handoff-node', h.to));
    if (h.artifact) {
      box.appendChild(el('span', 'journey-handoff-cap', '交接'));
      box.appendChild(el('span', 'journey-handoff-art', h.artifact));
    }
    return box;
  }

  function buildControls(model, actions) {
    const bar = el('div', 'journey-controls');
    bar.setAttribute('aria-label', '播放控制');

    const prev = el('button', 'journey-ctl');
    prev.type = 'button';
    prev.id = 'journeyPrevBtn';
    prev.disabled = !model.canPrev;
    prev.appendChild(icon('back'));
    prev.appendChild(el('span', null, '上一段'));
    prev.addEventListener('click', () => call(actions.onPrev));
    bar.appendChild(prev);

    const play = el('button', 'journey-ctl journey-ctl-play');
    play.type = 'button';
    play.id = 'journeyPlayBtn';
    play.disabled = !model.canPlay;
    if (model.final || model.interrupted) {
      play.appendChild(icon(model.final ? 'check' : 'clock'));
      play.appendChild(el('span', null, model.final ? '导览结束' : '手动查看'));
    } else if (model.playing) {
      play.appendChild(icon('pauseIc'));
      play.appendChild(el('span', null, '暂停'));
    } else {
      play.appendChild(icon('play'));
      play.appendChild(el('span', null, '播放'));
    }
    play.addEventListener('click', () => call(actions.onPlayPause));
    bar.appendChild(play);

    const next = el('button', 'journey-ctl');
    next.type = 'button';
    next.id = 'journeyNextBtn';
    next.disabled = !model.canNext;
    next.appendChild(el('span', null, '下一段'));
    next.appendChild(icon('next'));
    next.addEventListener('click', () => call(actions.onNext));
    bar.appendChild(next);

    if (model.secondsRemaining != null) {
      const t = el('span', 'journey-time');
      t.setAttribute('title', '本段剩余播放时间');
      t.appendChild(icon('clock'));
      t.appendChild(el('span', null, fmtClock(model.secondsRemaining)));
      bar.appendChild(t);
    }
    return bar;
  }

  function buildGuideFoot(model, actions) {
    const foot = el('footer', 'journey-guide-foot');

    const toSetup = el('button', 'journey-ghost');
    toSetup.type = 'button';
    toSetup.id = 'journeyToSetupBtn';
    toSetup.textContent = '仓库与依据';
    toSetup.addEventListener('click', () => call(actions.onSetup));
    foot.appendChild(toSetup);

    const wb = el('button', 'journey-workbench' + (model.final ? ' is-primary' : ''));
    wb.type = 'button';
    wb.id = 'journeyWorkbenchBtn';
    wb.textContent = '查看完整工作台';
    wb.addEventListener('click', () => call(actions.onShowWorkbench));
    foot.appendChild(wb);
    return foot;
  }

  window.CG_JOURNEY_UI = { render: render };
})();
