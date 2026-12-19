"""Re-run exactly the same added tests on sealed pre/post images. No host imports of project code."""
from __future__ import annotations

import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .inputs import _read, _relative
from .sandbox import SandboxError, SeatbeltSandbox


def clause_coverage(report, paired=None):
    """Map each obligation to actual citations, unresolved issues and linked test files."""
    checks = {c["requirement_id"]: c for c in report.get("clause_assessments", [])}
    facts = report.get("verification", {})
    if paired is None and not facts.get("stale"):
        paired = facts.get("final_regression", {}).get("paired")
    rows = []
    for clause in report.get("standard", {}).get("review_requirements", []):
        cid = clause["id"]
        review = checks.get(cid, {})
        findings = [f for f in report["findings"] if f["requirement_id"] == cid]
        linked = {p for f in findings for p in f["remediation"].get("changed_files", [])}
        tests = [t for t in (paired or {}).get("tests", []) if t["file"] in linked]
        gaps = review.get("missing_evidence", [])
        unresolved = [f["id"] for f in findings if not f["remediation"].get("applied")]
        fixed = sum(t["before"] == "fail" and t["after"] == "pass" for t in tests)
        tests_path = {f["id"]:{t["file"] for t in tests if t["file"] in f["remediation"].get("changed_files", [])} for f in findings}
        fixed_paths = {t["file"] for t in tests if t["before"] == "fail" and t["after"] == "pass"}
        missing_cases = [fid for fid, paths in tests_path.items() if not paths & fixed_paths]
        if not review:
            state = "尚未审查"
        elif gaps or review.get("applicability") == "needs_context":
            state = "待补证"
        elif review.get("applicability") == "not_applicable":
            state = "建议不适用"
        elif unresolved:
            state = "仍有待处理问题"
        elif any(t["after"] != "pass" for t in tests):
            state = "复测未通过"
        elif fixed and missing_cases:
            state = "部分问题有复测依据"
        elif fixed:
            state = "已复现关联问题"
        elif tests:
            state = "未复现原问题"
        else:
            state = "仅源码证据"
        rows.append({"id":cid, "title":clause["title"], "status":state,
                     "sources":[{"file":s["file"], "line":s["line_start"]} for s in review.get("sources", [])],
                     "missing":gaps, "unresolved":unresolved, "without_reproduction":missing_cases, "reproduced":fixed,
                     "findings":[f["id"] for f in findings], "tests":len(tests)})
    return rows


def test_paths(baseline, revised, runtime):
    def matches(name):
        path = Path(name)
        if runtime == "python":
            return path.name.startswith("test") and path.suffix == ".py"
        return path.suffix in {".js", ".mjs", ".cjs"} and re.search(r"(^|[./_-])(test|spec)(s?[./_-]|$)", name)
    return sorted(n for n in revised if n not in baseline and matches(n))


def _run(root, files, args, runtime, owner=None):
    with TemporaryDirectory(prefix="pair-", dir=root) as tmp:
        folder = Path(tmp) / "source"
        folder.mkdir()
        for name, data in files.items():
            path = _relative(folder, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        runner = SeatbeltSandbox(folder)
        if owner is not None:
            owner._independent_runner = runner
        try:
            if owner is not None and owner._cancelled.is_set():
                raise SandboxError("复测已取消")
            if not runner.probe()["available"]:
                raise SandboxError("隔离环境未通过验证")
            result = runner.execute(args, isolated=True, runtime=runtime)
        finally:
            if owner is not None:
                owner._independent_runner = None
        if any(result[k] for k in ("timed_out", "truncated", "cancelled")):
            raise ValueError("复测超时、输出截断或运行已取消")
        for name, data in files.items():
            if _read(_relative(folder, name)) != data:
                raise ValueError("测试修改了输入文件：" + name)
        return result


def _python(root, files, names, owner):
    source = Path(__file__).with_name("paired_worker.py").read_text()
    cmd = _run(root, files, ["-c", source, *names], "python", owner)
    if cmd["returncode"]:
        raise ValueError("测试加载或执行异常：" + cmd["stderr"].strip().split("\n")[-1][:240])
    rows = json.loads(cmd["stdout"])
    if not isinstance(rows, list) or not rows or len(rows) > 128:
        raise ValueError("新增测试为空或超过 128 项")
    status = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 3 or not all(isinstance(x, str) for x in row):
            raise ValueError("复测输出格式错误")
        file, name, outcome = row
        if file not in names or not name or outcome not in ("pass", "fail") or (file, name) in status:
            raise ValueError("测试名称或状态无效")
        status[file, name] = outcome
    if {k[0] for k in status} != set(names):
        raise ValueError("部分新增测试文件未执行")
    return status


def _node(root, files, names, owner):
    status = {}
    for file in names:
        cmd = _run(root, files, ["--test", file], "node", owner)
        text = cmd["stdout"]
        matches = list(re.finditer(r"^(not ok|ok) [0-9]+ - (.+)$", text, re.M))
        total = re.search(r"^# tests ([0-9]+)$", text, re.M)
        if not matches or not total or int(total[1]) != len(matches) or re.search(r"# (?:SKIP|TODO)|# (?:skipped|cancelled|todo) [1-9]", text):
            raise ValueError("Node 测试未完整执行或无法逐项配对：" + file)
        for index, match in enumerate(matches):
            name = match[2]
            if (file, name) in status:
                raise ValueError("Node 测试重名：" + name)
            end = matches[index+1].start() if index+1 < len(matches) else len(text)
            if match[1] == "not ok" and "ERR_ASSERTION" not in text[match.end():end]:
                raise ValueError("Node 测试执行异常：" + name)
            status[file, name] = "pass" if match[1] == "ok" else "fail"
        if cmd["returncode"] and not any(m[1] == "not ok" for m in matches):
            raise ValueError("Node 执行未完成")
    return status


def compare_tests(root, baseline, revised, runtime, owner=None):
    names = test_paths(baseline, revised, runtime)
    if not names:
        return None
    if len(names) > 16:
        raise ValueError("一次最多配对 16 个新增测试文件")
    execute = _python if runtime == "python" else _node
    before = execute(root, baseline | {name:revised[name] for name in names}, names, owner)
    after = execute(root, revised, names, owner)
    if before.keys() != after.keys():
        raise ValueError("两版实际运行的测试名称不一致，不能确认修复")
    rows = [{"file":f, "name":n, "before":value, "after":after[f,n]}
            for (f,n),value in before.items()]
    return {"runtime":runtime, "tests":rows, "total":len(rows),
            "before_passed":sum(v == "pass" for v in before.values()),
            "after_passed":sum(v == "pass" for v in after.values()),
            "reproduced":sum(r["before"] == "fail" and r["after"] == "pass" for r in rows)}


def compare_sample(bundle, report, output, postimages):
    """Strictly local: use packaged postimages matching the saved review, never a client patch."""
    from .projects import sha
    before = {name: _read(_relative(bundle["root"], name)) for name in bundle["files"]}
    changes = {change["file"]: change for change in report["changes"]}
    if (bundle["files"] != report["repository"]["baseline_sha256"]
            or bundle["files"] != {k: sha(v) for k,v in before.items()}
            or bundle["standard"] != report["standard"] or changes.keys() != postimages.keys()):
        raise ValueError("复测材料与已审查的记录不一致")
    revised = dict(before)
    for name, text in postimages.items():
        data = text.encode()
        if sha(data) != changes[name]["after_sha256"] or bundle["files"].get(name) != changes[name]["before_sha256"]:
            raise ValueError("补丁内容不匹配：" + name)
        revised[name] = data
    result = compare_tests(output, before, revised, "python")
    if not result:
        raise ValueError("此样例没有可复测的新增用例")
    if bundle["root"].parent.name == "cn-ledger":
        from .ledger_acceptance import verify_ledger
        result["database"] = verify_ledger(output, before, revised)
    return result


def retained_version(project, report, directory):
    """Match an adopted test to a frozen scope; require separate confirmation for every new run."""
    from .projects import sha, scan_repository
    from clauseguard_evidence.core import evidence_id
    record = json.loads(_read(_relative(directory, "adoption.json")))
    reg = report["verification"]["final_regression"]
    pair = reg.get("paired")
    decisions = report.get("collaboration", {}).get("reviews", [])
    if (not pair or not pair.get("reproduced") or reg["status"] != "passed"
            or reg.get("executor") != "host" or reg.get("stale")
            or report["repository"].get("project_id") != project["id"]
            or record.get("status") != "applied" or record.get("project_id") != project["id"]
            or not decisions or decisions[-1]["decision"] != "approve"
            or decisions[-1].get("snapshot_id") != evidence_id(report)):
        raise ValueError("仅能重跑已采纳且曾在原版复现问题的新增测试")
    adopted = {entry["file"]:entry["after_sha256"] for entry in record["files"]}
    tests = {t["file"] for t in pair["tests"]}
    if adopted != {c["file"]:c["after_sha256"] for c in report["changes"]}:
        raise ValueError("完整补丁与采纳记录不一致")
    old = report["repository"]["baseline_sha256"]
    paths = sorted((set(old) | set(adopted)) - {k for k,v in adopted.items() if v is None})
    scan = scan_repository(project["root"], source_paths="\n".join(paths), profile="source-review")
    if set(scan["hashes"]) != set(paths):
        raise ValueError("复测范围已变化，请重新选择项目文件")
    if any(t not in adopted or scan["hashes"].get(t) != adopted[t] for t in tests):
        raise ValueError("已保留的测试被改动，请重新审查后再运行")
    current = {name: data.encode() for name,data in scan["files"].items()} | scan["assets"]
    facts = {"files": scan["hashes"], "commit": scan["git_commit"], "branch":scan["git_branch"],
             "approved": decisions[-1]["snapshot_id"], "tests": sorted(tests), "runtime":pair["runtime"]}
    facts["digest"] = sha(json.dumps(facts, sort_keys=True).encode())
    return facts, current


def rerun_retained(root, report, version, current):
    pair = report["verification"]["final_regression"]["paired"]
    execute = _python if version["runtime"] == "python" else _node
    after = execute(root, current, version["tests"], None)
    previous = {(t["file"],t["name"]): t["after"] for t in pair["tests"]}
    if previous.keys() != after.keys():
        raise ValueError("当前运行与已采纳时的测试清单不同，请检查新版本")
    return {"version":version, "passed":sum(v=="pass" for v in after.values()), "total":len(after),
            "tests":[{"file":key[0], "name":key[1], "approved":v, "current":after[key]}
                     for key, v in previous.items()]}
