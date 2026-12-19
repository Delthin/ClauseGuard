"""Host-owned evidence binding. Pure Python; no execution, IO or SDK imports."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import PurePosixPath

SCHEMA = "evidence-bound-review/1"
SECTIONS = {
    "repository": (dict, "源码与仓库版本"),
    "standard": (dict, "审查条款"),
    "clause_assessments": (list, "条款判断"),
    "changes": (list, "补丁"),
    "commands": (list, "命令记录"),
    "verification": (dict, "验证结果"),
    "findings": (list, "发现与处置"),
    "independent": (dict, "独立验收"),
    "input_profile": (str, "审查模式"),
}


def evidence_id(report: dict) -> str:
    """Hash facts, not timestamps or agent-authored summaries."""
    facts = {
        'baseline': report.get('repository', {}).get('baseline_sha256'),
        'standard': report.get('standard'),
        'clause_assessments':report.get('clause_assessments',[]),
        'changes': [{k: change.get(k) for k in ('file', 'before_sha256', 'after_sha256')}
                    for change in report.get('changes', [])],
        'commands': [command.get('id') for command in report.get('commands', [])],
        'verification': report.get('verification', {}),
        'findings': report.get('findings', []),
    }
    return hashlib.sha256(json.dumps(facts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def only_added_tests(changes: list[dict]) -> bool:
    """An automated review with no findings may add unittest files as evidence."""
    for change in changes:
        path = PurePosixPath(change["file"])
        if change["before_sha256"] is not None or not path.name.startswith("test") or path.suffix != ".py":
            return False
    return True


def approval_blockers(report: dict, *, source_review: bool, execution_enabled: bool) -> list[str]:
    """Check the patch and host verdicts for both the workbench and saved approvals."""
    changes = {item["file"]: item["after_sha256"] for item in report["changes"]}
    linked = set()
    for finding in report["findings"]:
        disposition = finding["remediation"].get("disposition")
        if not disposition or disposition.get("current") is not True:
            return ["每项发现都需要与当前版本一致的处置记录。"]
        files = disposition["files"]
        if disposition["status"] == "addressed" and not files:
            return ["标为已处理的发现必须关联实际修改的文件。"]
        if any(path not in changes or changes[path] != digest for path, digest in files.items()):
            return ["处置记录与当前补丁中的文件版本不一致，请重新审查。"]
        linked.update(files)
    if (changes.keys() - linked
            and (source_review or report["findings"] or not only_added_tests(report["changes"]))):
        return ["补丁中存在没有关联处置记录的文件。"]

    v = report["verification"]
    regression = v["final_regression"]
    if v["integrity_status"] != "passed" or v.get("integrity_errors") or v["original_tests_unchanged"] is not True:
        return ["完整性检查未通过，请核对源码和受保护的原有测试。"]
    if v["stale"] or regression.get("stale", False) is not False:
        return ["验证记录已过期，请在当前版本上重新验证。"]
    if v["execution_requested"] != execution_enabled or (not source_review and not execution_enabled):
        return ["测试执行记录与确认的审查模式不一致。"]
    expected = "not_run" if source_review else "passed"
    if v["status"] != expected or report["independent"]["after"]["status"] != expected:
        return ["审查模式与独立验收结果不符，请核对本轮验收记录。"]
    if execution_enabled:
        if regression.get("executor") != "host" or regression["status"] != "passed":
            return ["需要宿主在当前版本上独立执行并通过回归测试。"]
    elif regression["status"] != "not_run" or "command" in regression or "project_command" in regression:
        return ["未请求执行测试，本轮回归应记录为 not_run。"]
    return []


class EvidenceError(ValueError):
    def __init__(self, status: str, field: str, message: str):
        super().__init__(message)
        self.status, self.field = status, field


def _require(value: dict, key: str, kind: type, path: str):
    field = f"{path}.{key}" if path else key
    if key not in value or value[key] is None:
        raise EvidenceError("missing_evidence", field, f"缺少必要证据：{field}")
    if type(value[key]) is not kind:
        raise EvidenceError("invalid_input", field, f"字段类型错误：{field} 应为 {kind.__name__}")
    return value[key]


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _hash(value) -> bool:
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _validated_sections(report: dict) -> dict[str, str]:
    if type(report) is not dict:
        raise EvidenceError("invalid_input", "report", "当前证据必须是 JSON 对象")
    for name, (kind, _) in SECTIONS.items():
        _require(report, name, kind, "")
    baseline = _require(report["repository"], "baseline_sha256", dict, "repository")
    if not baseline:
        raise EvidenceError("missing_evidence", "repository.baseline_sha256", "缺少源码文件清单")
    if any(not isinstance(p, str) or not p or not _hash(h) for p, h in baseline.items()):
        raise EvidenceError("invalid_input", "repository.baseline_sha256", "源码清单中的路径或 SHA-256 格式有误")
    for key in ("name", "version"):
        if not _require(report["standard"], key, str, "standard").strip():
            raise EvidenceError("missing_evidence", f"standard.{key}", "审查依据必须具备名称和版本")
    for key in ("requirements", "review_requirements"):
        if key in report["standard"]:
            rules = _require(report["standard"], key, list, "standard")
            for rule in rules:
                if type(rule) is not dict:
                    raise EvidenceError("invalid_input", f"standard.{key}", "规则或条款必须是对象")
                for field in ("id", "text"):
                    if not _require(rule, field, str, f"standard.{key}[]").strip():
                        raise EvidenceError("missing_evidence", f"standard.{key}[].{field}", "规则或条款必须提供标识与原文")
    requirements = report["standard"].get("requirements", []) + report["standard"].get("review_requirements", [])
    if not requirements:
        raise EvidenceError("missing_evidence", "standard", "审查依据缺少实际规则或条款原文")
    if report["input_profile"] not in {"source-review", "html-form-labels", "web-accessibility"}:
        raise EvidenceError("invalid_input", "input_profile", "未知审查模式")
    paths = set()
    for item in report["changes"]:
        if type(item) is not dict:
            raise EvidenceError("invalid_input", "changes", "补丁项必须是对象")
        path = _require(item, "file", str, "changes[]")
        if not path or path in paths:
            raise EvidenceError("invalid_input", "changes", "修改文件路径为空或重复")
        for key in ("before_sha256", "after_sha256"):
            if key not in item:
                raise EvidenceError("missing_evidence", f"changes[].{key}", "新增或删除也必须显式提供 null 版本")
            if item[key] is not None and not _hash(item[key]):
                raise EvidenceError("invalid_input", f"changes[].{key}", "文件版本必须为 SHA-256 或 null")
        if item["before_sha256"] != baseline.get(path) or item["before_sha256"] == item["after_sha256"]:
            raise EvidenceError("invalid_input", "changes", "补丁基线不匹配或没有实际版本变化")
        if not _require(item, "patch", str, "changes[]").strip():
            raise EvidenceError("missing_evidence", "changes[].patch", "修改需要实际补丁文本")
        paths.add(path)
    for finding in report["findings"]:
        if type(finding) is not dict:
            raise EvidenceError("invalid_input", "findings", "发现必须是对象")
        remediation = _require(finding, "remediation", dict, "findings[]")
        disposition = _require(remediation, "disposition", dict, "findings[].remediation")
        files = _require(disposition, "files", dict, "disposition")
        _require(disposition, "current", bool, "disposition")
        if _require(disposition, "status", str, "disposition") not in {"addressed", "retained", "needs_decision"}:
            raise EvidenceError("invalid_input", "disposition.status", "未知问题处置状态")
        if not isinstance(disposition.get("reason"), str) or not disposition["reason"].strip():
            raise EvidenceError("missing_evidence", "disposition.reason", "问题处置需要具体理由")
        if any(not isinstance(path, str) or (digest is not None and not _hash(digest)) for path, digest in files.items()):
            raise EvidenceError("invalid_input", "disposition.files", "处置关联必须提供文件路径及 SHA-256 或 null")
    v = report["verification"]
    for key in ("stale", "original_tests_unchanged", "execution_requested"):
        _require(v, key, bool, "verification")
    for key in ("status", "integrity_status", "method"):
        _require(v, key, str, "verification")
    regression = _require(v, "final_regression", dict, "verification")
    _require(regression, "status", str, "verification.final_regression")
    source_review = report["input_profile"] == "source-review"
    if v["method"] != ("source-review" if source_review else "automated"):
        raise EvidenceError("invalid_input", "verification.method", "验证方法与审查模式不一致")
    commands = [key for key in ("command", "project_command") if key in regression]
    if regression["status"] == "passed":
        if _require(regression, "executor", str, "verification.final_regression") != "host":
            raise EvidenceError("invalid_input", "verification.final_regression.executor",
                                "回归测试必须由宿主独立执行")
        if not commands:
            raise EvidenceError("missing_evidence", "verification.final_regression", "回归通过需要宿主真实执行记录")
        for name in commands:
            field = f"verification.final_regression.{name}"
            command = _require(regression, name, dict, "verification.final_regression")
            for key, kind in (("id", str), ("arguments", list), ("returncode", int),
                              ("stdout", str), ("stderr", str), ("timed_out", bool),
                              ("truncated", bool), ("cancelled", bool)):
                _require(command, key, kind, field)
            if not command["id"].strip() or not command["arguments"]:
                raise EvidenceError("missing_evidence", field, "宿主回归缺少命令标识或参数")
            if any(type(arg) is not str for arg in command["arguments"]):
                raise EvidenceError("invalid_input", f"{field}.arguments", "命令参数必须为字符串")
            if command["returncode"] != 0 or any(command[k] for k in ("timed_out", "truncated", "cancelled")):
                raise EvidenceError("missing_evidence", field, "回归标为通过，但命令没有成功完整执行")
    for phase in ("before", "after"):
        check = _require(report["independent"], phase, dict, "independent")
        _require(check, "status", str, f"independent.{phase}")
    ids = []
    for command in report["commands"]:
        if type(command) is not dict:
            raise EvidenceError("invalid_input", "commands", "命令证据必须是对象")
        ids.append(_require(command, "id", str, "commands[]"))
    if any(not value.strip() for value in ids) or len(ids) != len(set(ids)):
        raise EvidenceError("invalid_input", "commands", "命令标识为空或重复")
    if _require(v, "agent_self_tests", list, "verification") != report["commands"]:
        raise EvidenceError("invalid_input", "verification.agent_self_tests", "命令事实与验证中的自测记录不一致")
    if source_review and not v["execution_requested"] and report["commands"]:
        raise EvidenceError("invalid_input", "commands", "未请求执行的静态审查不能包含执行记录")

    # Reading more files changes presentation counters, not the approved source.
    repository = {key: value for key, value in report["repository"].items()
                  if key not in {"files_reviewed", "reviewed_paths"}}
    sections = {}
    for name in SECTIONS:
        try:
            sections[name] = _digest(repository if name == "repository" else report[name])
        except (TypeError, ValueError, OverflowError, RecursionError) as exc:
            raise EvidenceError("invalid_input", name, f"{name} 必须是有限值 JSON 数据") from exc
    return sections


def _binding_blockers(report: dict) -> list[str]:
    return approval_blockers(report, source_review=report["input_profile"] == "source-review",
                             execution_enabled=report["verification"]["execution_requested"])


def bind_approval(report: dict, review: dict) -> dict:
    """Host-only: capture a newly issued approval against its exact evidence."""
    sections = _validated_sections(report)
    if type(review) is not dict or review.get("decision") != "approve" or review.get("issues") != []:
        raise ValueError("Only an explicit approval with an empty issues list can be bound")
    if not isinstance(review.get("summary"), str) or not review["summary"].strip():
        raise ValueError("Approval requires the independent reviewer summary")
    if "snapshot_id" in review and review["snapshot_id"] != evidence_id(report):
        raise ValueError("The ClauseGuard review is already stale")
    blockers = _binding_blockers(report)
    if blockers:
        raise ValueError("; ".join(blockers))
    return {"schema": SCHEMA, "review": copy.deepcopy(review),
            "sections": sections, "snapshot_id": _digest(sections)}


def check_approval(report: dict, approval: dict | None) -> dict:
    """Check current host evidence against a trusted stored binding; never issue approval."""
    def result(status, reasons, **extra):
        return {"success": status not in {"invalid_input", "missing_evidence"},
                "status": status, "valid": status == "valid", "reasons": reasons, **extra}
    try:
        current = _validated_sections(report)
    except EvidenceError as exc:
        return result(exc.status, [str(exc)], fields=[exc.field])
    if approval is None:
        return result("missing_evidence", ["缺少宿主保存的审查批准绑定"], fields=["approval"])
    if type(approval) is not dict or approval.get("schema") != SCHEMA:
        return result("invalid_input", ["未知批准绑定格式；需要 evidence-bound-review/1"])
    review = approval.get("review")
    sections = approval.get("sections")
    if (type(review) is not dict or type(sections) is not dict or set(sections) != set(SECTIONS)
            or any(not _hash(value) for value in sections.values())
            or approval.get("snapshot_id") != _digest(sections)):
        return result("invalid_input", ["批准绑定字段缺失、摘要损坏或格式错误"])
    if not isinstance(review.get("summary"), str) or not review["summary"].strip():
        return result("invalid_input", ["批准缺少独立审查理由"])
    if review.get("decision") != "approve" or review.get("issues") != []:
        return result("not_approved", ["审查决定未批准或仍包含待解决问题"])
    changed = [name for name in SECTIONS if current[name] != sections[name]]
    if changed:
        labels = "、".join(SECTIONS[name][1] for name in changed)
        return result("changed", [f"批准后，{labels}已变化。请重新审查当前版本。"],
                      changed_sections=changed, current_snapshot_id=_digest(current))
    if "snapshot_id" in review and review["snapshot_id"] != evidence_id(report):
        return result("invalid_input", ["原审查记录与保存的批准版本不一致，请核对原始报告。"],
                      fields=["review.snapshot_id"])
    blockers = _binding_blockers(report)
    if blockers:
        return result("missing_evidence", blockers)
    return result("valid", ["当前源码、条款、补丁及验证证据与批准时一致"],
                  current_snapshot_id=approval["snapshot_id"],
                  scope="source_review" if report["input_profile"] == "source-review" else "automated_checks")
