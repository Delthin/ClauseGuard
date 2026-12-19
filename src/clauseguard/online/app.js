"use strict";
const $ = (id) => document.getElementById(id);
const esc = (s) =>
  String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const pre = (s) => `<pre>${esc(s)}</pre>`;
const fold = (title, content, open = false) =>
  `<details${open ? " open" : ""}><summary>${esc(title)}</summary>${content}</details>`;
const opts = (values) =>
  values
    .map(([id, label]) => `<option value="${esc(id)}">${esc(label)}</option>`)
    .join("");
const roles = {
  inspector: "检查",
  repairer: "修复",
  reviewer: "独立复核",
  reporter: "报告",
};
const names = {
  "cn-ledger": ["已记账凭证", "财政部会计软件规范"],
  eu261: ["航班取消赔偿", "欧盟 EC 261/2004"],
  "internal-billing": ["预付订单结算", "企业内部制度"],
  "be-invoice": ["比利时电子发票", "Peppol BIS Billing"],
  "de-withdrawal": ["德国网店撤回回执", "德国民法典 § 356a"],
  "de-price": ["德国耳机促销", "价格标示条例 § 11"],
  jsonpointer: ["JSON Pointer", "RFC 6901"],
  jsonpatch: ["JSON Patch", "RFC 6902"],
  robotparser: ["CPython 爬虫规则", "RFC 9309"],
};
let config,
  sourceFiles = [],
  preview,
  timer,
  resultId,
  route = 0;
function warn(message = "") {
  $("alert").textContent = message;
  $("alert").hidden = !message;
}
function action(fn) {
  return async (e) => {
    warn();
    try {
      await fn(e);
    } catch (err) {
      warn(err.message);
    }
  };
}
async function api(path, payload) {
  const response = await fetch(
    "api/" + path,
    payload === undefined
      ? {}
      : {
          method: "POST",
          headers: {
            "X-ClauseGuard": "1",
            "Content-Type":
              payload instanceof File ? "application/pdf" : "application/json",
          },
          body: payload instanceof File ? payload : JSON.stringify(payload),
        },
  );
  const value = await response.json().catch(() => null);
  if (!response.ok || !value)
    throw Error(
      value?.detail ||
        (response.status === 413
          ? "上传过大，请缩小范围。"
          : "服务暂时不可用，请重试。"),
    );
  return value;
}
function diff(changes) {
  return (
    changes
      .map(
        (c) =>
          `<h3>${esc(c.file)}</h3><pre class="diff">` +
          c.patch
            .split("\n")
            .map(
              (line) =>
                `<span class="${line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : ""}">${esc(line)} </span>`,
            )
            .join("") +
          "</pre>",
      )
      .join("") || "本次没有生成补丁。"
  );
}
function pairedView(p) {
  if (!p) return "";
  const rows =
    p.database?.cases ||
    p.tests.map((t) => ({
      name: t.name,
      before_match: t.before === "pass",
      after_match: t.after === "pass",
    }));
  const count = (k) => rows.filter((r) => r[k]).length;
  const flag = (pass) =>
    pass
      ? `<strong class="ok">✓ 通过</strong>`
      : `<strong class="bad">× 失败</strong>`;
  const label = p.database ? "数据库操作" : "新增测试";
  const detail = (r) => {
    if (!r.before) return "";
    const format = (v) =>
      v
        .map(
          ([id, num, status, cents]) =>
            `${id}　${num ?? "—"}　${status === "posted" ? "已记账" : "草稿"}　¥${(cents / 100).toLocaleString("zh-CN")}`,
        )
        .join("\n");
    return `<div class="compare"><div>原版数据${pre(format(r.before))}</div><div>修复版数据${pre(format(r.after))}</div></div>`;
  };
  return (
    `<details class="tests"><summary>${label}复测　<span class="bad">${count("before_match")}/${rows.length}</span>　→　<span class="ok">${count("after_match")}/${rows.length}</span> 通过</summary><div class="testrow"><b>同一组${label}</b><b>原版</b><b>修复版</b></div>` +
    rows
      .map((r) => {
        const row = `<span class="testrow"><span>${esc(r.name)}</span>${flag(r.before_match)}${flag(r.after_match)}</span>`;
        return r.before
          ? `<details><summary>${row}</summary>${detail(r)}</details>`
          : row;
      })
      .join("") +
    "</details>"
  );
}
function reportView(el, r, input, base) {
  const live = !input,
    doc = r.standard.document,
    repo = r.repository,
    team = r.collaboration,
    sums = r.summary;
  const downloads = [
    ["report.html", "下载报告"],
    ["report.json", "JSON"],
    ["changes.patch", "下载补丁"],
  ]
    .filter(([n]) => n !== "changes.patch" || r.changes.length)
    .map(([n, l]) => `<a href="api/${base}/${n}" download="${n}">${l} ↓</a>`)
    .join("");
  const status =
    {
      approve: "独立复核已批准",
      request_changes: "复核要求修改",
      insufficient_evidence: "复核证据不足",
    }[team.review_status] || "独立复核未完成";
  const findings = r.findings
    .map((f, i) => {
      const d = f.remediation?.disposition;
      return `<details class="finding" ${i ? "" : "open"}><summary><span class="ref">${esc(f.id)}</span> ${esc(f.title)}</summary><div class="inside"><small>${esc(f.requirement_id)}　·　${esc(f.file)} : ${f.line_start}–${f.line_end}</small>${pre(f.evidence.snippet)}<p>${esc(f.evidence.explanation)}</p>${d ? `<h3>${d.status === "addressed" ? "修复说明" : "待处理"}</h3><p>${esc(d.reason)}</p>` : ""}</div></details>`;
    })
    .join("");
  const docLink = doc?.source_url?.startsWith("https://")
    ? `<a target="_blank" rel="noopener" href="${esc(doc.source_url)}">查看来源 ↗</a>`
    : "";
  const basis = doc
    ? fold(doc.title + " · " + doc.version, pre(doc.text) + docLink)
    : "";
  const evidence = (r.clause_assessments || [])
    .map((a) =>
      fold(
        a.requirement_id + " · 条款意见",
        `<p>${esc(a.summary)}</p>` +
          pre(
            (a.sources || [])
              .map((s) => `${s.file} : ${s.line_start}–${s.line_end}`)
              .join("\n"),
          ),
      ),
    )
    .join("");
  const agents = (team.runs || [])
    .map((a, i) => {
      const events = r.timeline.filter(
        (t) => t.agent_id === a.id && t.tool && t.status !== "running",
      );
      return fold(
        `${roles[a.role]} · 第 ${a.attempt} 轮 · ${a.tools_called} 次工具调用`,
        events
          .map((t) =>
            fold(
              t.title,
              `<p>${esc(t.reason)}</p>` +
                pre(JSON.stringify(t.result, null, 2)),
            ),
          )
          .join("") + pre(a.summary || a.status),
        i === 0,
      );
    })
    .join("");
  const panels = {
    审查发现:
      basis +
      pairedView(input?.paired) +
      (findings || "<p>本次没有记录发现。</p>") +
      evidence,
    代码差异: diff(r.changes),
    协作轨迹: agents || "尚无记录",
  };
  if (input)
    panels["原始源码"] = input.files
      .map((f) => fold(f.path, pre(f.content)))
      .join("");
  el.innerHTML =
    `<div class="row heading"><h1>${esc(repo.name)}</h1>${live ? "" : '<button class="primary push" id="use">用此案例审查 ↗</button>'}</div>` +
    `<div class="meta">${live ? "在线静态审查 · 未运行项目测试" : "真实运行回放"}　/　${esc(r.agent.model)}　/　${r.agent.tools_called} 次工具调用　/　完整读取 ${repo.files_reviewed ?? 0} / ${repo.files_in_snapshot ?? 0} 个文件</div>` +
    `<section class="verdict"><h2>${sums.findings} 处发现，${sums.addressed ?? 0} 处已复核修复</h2><p>${esc(r.agent.summary || r.error || status)}</p><div class="row actions"><b>${esc(status)}</b><span class="push"></span>${downloads}</div></section>` +
    `<div class="tabs">${Object.keys(panels)
      .map((n) => `<button>${n}</button>`)
      .join("")}</div><div class="body"></div>`;
  const buttons = [...el.querySelectorAll(".tabs button")];
  buttons.forEach(
    (b) =>
      (b.onclick = () => {
        buttons.forEach((x) => x.classList.toggle("active", x === b));
        el.querySelector(".body").innerHTML = panels[b.textContent];
      }),
  );
  buttons[0].click();
  if (input)
    $("use").onclick = () => {
      if (sourceFiles.length && !confirm("用此案例替换编辑区的源码和条款？"))
        return;
      loadSample(input);
      location.hash = "review";
    };
}
async function navigate() {
  const id = ++route,
    slug = location.hash.slice(1) || "cn-ledger",
    live = slug === "review";
  clearTimeout(timer);
  warn();
  window.scrollTo(0, 0);
  $("library").hidden = live;
  $("live").hidden = !live;
  $("navLive").classList.toggle("active", live);
  $("navCases").classList.toggle("active", !live);
  if (live) return monitor();
  $("key").value = "";
  $("consent").checked = false;
  update();
  if (!Object.hasOwn(names, slug)) {
    location.hash = "cn-ledger";
    return;
  }
  $("mobile").value = slug;
  document
    .querySelectorAll("#cases a")
    .forEach((a) => a.classList.toggle("picked", a.hash === "#" + slug));
  $("detail").textContent = "正在读取真实记录…";
  const base = "examples/" + slug;
  const [report, input] = await Promise.all([
    api(base + "/report.json"),
    api(base + "/input"),
  ]);
  if (id === route) reportView($("detail"), report, input, base);
}
const bytes = (text) => new TextEncoder().encode(text).length;
const chosen = () => sourceFiles.filter((f) => f.selected);
const matched = () =>
  sourceFiles.filter((f) =>
    f.path.toLowerCase().includes($("filter").value.trim().toLowerCase()),
  );
const current = () => sourceFiles[Number.parseInt($("paths").value, 10)];
function stats() {
  const list = chosen();
  $("stats").textContent =
    `已选 ${list.length} / ${sourceFiles.length} 个文件，${(list.reduce((n, f) => n + f.bytes, 0) / 1024).toLocaleString("zh-CN", { maximumFractionDigits: 1 })} KiB · 仅上传已选文件`;
}
function showFile() {
  const f = current();
  $("code").value = f?.content || "";
  $("included").checked = !!f?.selected;
  $("code").disabled = $("included").disabled = !f;
}
function filter() {
  const selected = $("paths").value;
  const rows = matched();
  $("paths").innerHTML = opts(
    rows.map((f) => [f.index, (f.selected ? "✓ " : "− ") + f.path]),
  );
  if (rows.some((f) => String(f.index) === selected))
    $("paths").value = selected;
  showFile();
  stats();
}
function update() {
  $("start").disabled = !(
    preview &&
    $("consent").checked &&
    $("key").value.trim() &&
    $("model").value.trim() &&
    config.remaining > 0
  );
}
function edit() {
  preview = null;
  $("consent").disabled = false;
  $("consent").checked = false;
  $("scope").replaceChildren();
  $("preview").hidden = $("inputs").disabled = $("prefill").disabled = false;
  $("back").hidden = true;
  update();
}
function populate(files, name, skipped = []) {
  edit();
  sourceFiles = files.map((f, index) => ({
    ...f,
    index,
    selected: true,
    bytes: bytes(f.content),
  }));
  $("filter").value = "";
  $("project").value = name;
  $("source").hidden = !files.length;
  filter();
  $("omitted").hidden = !skipped.length;
  $("omitted").querySelector("summary").textContent =
    `已排除 ${skipped.length} 个文件，查看路径`;
  $("omitted").querySelector("pre").textContent = skipped.join("\n");
}
function loadSample(input) {
  forgetOriginal();
  populate(input.files, input.name);
  for (const k of ["title", "version"]) $(k).value = input.document[k];
  $("policy").value = input.document.text;
}
$("prefill").onclick = action(async () =>
  loadSample(await api("examples/cn-ledger/input")),
);
$("paths").onchange = showFile;
$("filter").oninput = filter;
$("included").onchange = () => {
  current().selected = $("included").checked;
  filter();
};
$("code").oninput = () => {
  const f = current();
  f.content = $("code").value;
  f.bytes = bytes(f.content);
  stats();
};
for (const mode of ["include", "exclude"])
  $(mode).onclick = () => {
    matched().forEach((f) => (f.selected = mode === "include"));
    filter();
  };
for (const type of ["Folder", "Zip", "Files", "Doc"]) {
  const input = $(type.toLowerCase());
  $("pick" + type).onclick = () => input.click();
  input.onchange = action(async () => {
    const files = Array.from(input.files);
    input.value = "";
    if (!files.length) return;
    const f = files[0];
    $("inputs").disabled = $("preview").disabled = $("prefill").disabled = true;
    try {
      if (type === "Doc") {
        if (f.name.toLowerCase().endsWith(".pdf")) {
          const res = await api("pdf", f);
          if (res.error) throw Error(res.error);
          $("policy").value = res.pages.join("\n\n");
        } else
          $("policy").value = new TextDecoder("utf-8", { fatal: true }).decode(
            await f.arrayBuffer(),
          );
        forgetOriginal();
        $("title").value = f.name;
        $("version").value = new Date(f.lastModified)
          .toISOString()
          .slice(0, 10);
        return;
      }
      $("stats").textContent = "正在本地读取源码…";
      const worker = new Worker("assets/archive.js");
      try {
        const data = await new Promise((resolve, reject) => {
          worker.onmessage = (e) => resolve(e.data);
          worker.onerror = () =>
            reject(Error("读取失败，请检查压缩包或选择目录。"));
          worker.postMessage({
            files,
            zip: type === "Zip",
            fileLimit: config.fileLimit,
          });
        });
        if (data.error) throw Error(data.error);
        populate(
          data.result,
          (f.webkitRelativePath || f.name).split("/")[0],
          data.skipped,
        );
      } finally {
        worker.terminate();
        stats();
      }
    } finally {
      $("inputs").disabled =
        $("preview").disabled =
        $("prefill").disabled =
          false;
    }
  });
}
$("provider").onchange = () => {
  const [base, model] = config.providers[$("provider").value];
  $("endpoint").textContent = base;
  $("model").value = model;
  $("key").value = "";
  $("consent").checked = false;
  update();
};
for (const id of ["key", "model", "consent"]) $(id).oninput = update;
$("back").onclick = edit;
function clausePicker(clauses) {
  const lines = $("policy").value.split("\n");
  const line = (c) => {
    const original = lines[c.line_start - 1]?.trim() || "";
    const title = original.startsWith("第") ? original.slice(0, 160) : c.title;
    return esc(c.id + " · " + c.line_start + "–" + c.line_end + " 行　" + title);
  };
  if (clauses.length < 2)
    return fold("按原文行号核对条款", line(clauses[0]), true);
  const rows = clauses
    .map(
      (c, i) =>
        '<label class="row check"><input type="checkbox" checked value="' +
        i +
        '">' +
        line(c) +
        "</label>",
    )
    .join("");
  return fold(
    "按原文行号核对条款",
    '<p class="muted">默认包含全部段落。可按需勾选部分章节，重新生成快照。长文档可能需要分次审查，请核对报告中的实际覆盖范围。</p>' +
      '<div class="row actions"><button id="allClauses">全选</button><button id="noClauses">清空选择</button><button id="applyClauses" disabled>仅审所选段落</button></div>' +
      '<div id="chapters">' +
      rows +
      "</div>",
    true,
  );
}
function bindPicker() {
  if (!$("chapters")) return;
  const boxes = [...$("chapters").querySelectorAll("input")];
  const sync = () => {
    const n = boxes.filter((b) => b.checked).length;
    $("applyClauses").disabled = !n || n === boxes.length;
    $("applyClauses").textContent = "重新预览所选 " + n + " 段";
    $("consent").disabled = n !== boxes.length;
    $("consent").checked = false;
    update();
  };
  $("chapters").onchange = sync;
  $("allClauses").onclick = () => {
    boxes.forEach((b) => (b.checked = true));
    sync();
  };
  $("noClauses").onclick = () => {
    boxes.forEach((b) => (b.checked = false));
    sync();
  };
  $("applyClauses").onclick = () => {
    const original = $("policy").value;
    const lines = original.split("\n");
    const selected = preview.clauses.filter((_, i) => boxes[i].checked);
    if (!$("restore").original) $("restore").original = original;
    $("restore").hidden = false;
    $("policy").value = selected
      .map((c) => lines.slice(c.line_start - 1, c.line_end).join("\n"))
      .join("\n\n");
    edit();
    $("preview").click();
  };
  sync();
}
function forgetOriginal() {
  $("restore").original = null;
  $("restore").hidden = true;
}
$("restore").onclick = () => {
  $("policy").value = $("restore").original;
  forgetOriginal();
};
$("preview").onclick = action(async () => {
  const list = chosen();
  if (!list.length || !$("policy").value.trim())
    throw Error("请选择源码并填写条款原文。");
  if (
    list.length > config.countLimit ||
    list.reduce((n, f) => n + f.bytes, 0) > config.totalLimit
  )
    throw Error(
      "请按路径选择相关模块。静态快照支持 12000 个文件、64 MiB 文本。",
    );
  if (bytes($("policy").value) > 524288)
    throw Error("规范原文超过 512 KiB，请选取相关章节。");
  $("inputs").disabled = $("preview").disabled = $("prefill").disabled = true;
  $("preview").textContent = "正在准备…";
  try {
    preview = await api("prepare", {
      name: $("project").value,
      files: list.map(({ path, content }) => ({ path, content })),
      document: {
        title: $("title").value,
        version: $("version").value,
        text: $("policy").value,
      },
    });
    $("scope").innerHTML =
      `<h2>确认 ${preview.count} 个文件和 ${preview.clauses.length} 个条款段落</h2><small>快照 ${esc(preview.digest.slice(0, 16))} · 15 分钟内有效</small>` +
      fold("查看文件清单", pre(list.map((f) => f.path).join("\n"))) +
      clausePicker(preview.clauses);
    bindPicker();
    $("consent").checked = false;
    $("back").hidden = false;
    $("preview").hidden = true;
    $("scope").scrollIntoView({ block: "nearest" });
    update();
  } catch (e) {
    edit();
    throw e;
  } finally {
    $("preview").disabled = false;
    $("preview").textContent = "上传并核对范围";
  }
});
$("start").onclick = action(async () => {
  $("start").disabled = true;
  const request = {
    digest: preview.digest,
    key: $("key").value.trim(),
    model: $("model").value.trim(),
    provider: $("provider").value,
    consent: $("consent").checked,
  };
  $("key").value = "";
  try {
    await api("start", request);
    edit();
    window.scrollTo(0, 0);
  } finally {
    request.key = "";
    await monitor();
  }
});
async function monitor() {
  clearTimeout(timer);
  const id = route;
  try {
    const s = await api("state");
    if (id !== route) return;
    config = s;
    $("quota").textContent = `今天还可运行 ${s.remaining} / ${s.daily} 次`;
    const active = ["queued", "running"].includes(s.state),
      exists = active || ["done", "failed"].includes(s.state);
    $("progress").hidden = !exists;
    $("editor").hidden = exists;
    $("result").hidden = !s.available;
    if (!exists) {
      if (preview && preview.digest !== s.digest) edit();
      update();
      return;
    }
    const events = (s.events || []).slice(-7).reverse();
    $("progress").innerHTML =
      `<div class="row"><h2>${esc({ queued: `排队中 · 第 ${s.position} 位`, running: "四智能体正在审查", done: "审查完成", failed: "本次未完成" }[s.state])}</h2><button class="push" id="clear">${active ? "取消并清除" : "清除结果，开始新审查"}</button></div>` +
      `<p>${esc(s.error || (active ? "可切换到案例回放，稍后回到此页。" : "请下载需要的报告和补丁，1 小时后自动清除。"))}</p>` +
      (active
        ? events
            .map(
              (t) =>
                `<p class="event">${esc(new Date(t.time).toLocaleTimeString())}　${esc(roles[t.actor])}　${esc(t.title)} · ${esc({ running: "进行中", completed: "完成", failed: "失败" }[t.status])}</p>`,
            )
            .join("")
        : "");
    $("clear").onclick = action(async () => {
      if (!confirm("清除当前任务及服务器上的报告？此操作无法撤销。")) return;
      clearTimeout(timer);
      await api("clear", {});
      resultId = null;
      $("result").replaceChildren();
      edit();
      await monitor();
    });
    if (s.available && resultId !== s.digest) {
      const r = await api("result/report.json");
      reportView($("result"), r, null, "result");
      resultId = s.digest;
    }
    if (active) timer = setTimeout(monitor, 3000);
  } catch (e) {
    warn(e.message);
    if (id === route) timer = setTimeout(monitor, 6000);
  }
}
$("film").onclick = () => {
  $("video").showModal();
  $("video").querySelector("video").play();
};
$("close").onclick = () => $("video").close();
$("video").onclose = () => $("video").querySelector("video").pause();
window.addEventListener("pagehide", () => {
  $("key").value = "";
});
action(async () => {
  config = await api("state");
  $("film").hidden = !config.video;
  $("cases").innerHTML = Object.keys(config.examples)
    .map(
      (k, i) =>
        `<a href="#${k}"><b>${esc(names[k][0])}</b><small>${esc(names[k][1])}</small></a>`,
    )
    .join("");
  $("mobile").innerHTML = opts(Object.entries(config.examples));
  $("mobile").onchange = () => (location.hash = $("mobile").value);
  $("provider").innerHTML = opts(
    Object.keys(config.providers).map((k) => [k, k]),
  );
  $("provider").onchange();
  window.onhashchange = action(navigate);
  await navigate();
})();
