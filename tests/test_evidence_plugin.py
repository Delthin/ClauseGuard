"""Independent binding, trust-boundary failures and ClauseGuard protocol regression."""
import asyncio
import copy
import importlib.util
import json
import hashlib
from pathlib import Path

import pytest
from clauseguard_evidence import bind_approval, check_approval
from clauseguard_evidence.core import approval_blockers, evidence_id

SPEC = importlib.util.spec_from_file_location("evidence_example",
    Path(__file__).parents[1] / "plugins/clauseguard/examples/standalone.py")
example = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(example)


def binding(report):
    return bind_approval(report, {"decision": "approve", "summary": "Reviewed source; no runtime claims.", "issues": []})


def test_three_states_and_readonly_inputs():
    for expected, report, approval in example.scenarios():
        before = copy.deepcopy((report, approval))
        assert check_approval(report, approval)["status"] == expected
        assert (report, approval) == before


@pytest.mark.parametrize("section", ["repository", "standard", "clause_assessments", "commands", "verification", "findings", "independent"])
def test_every_evidence_section_invalidates_old_approval(section):
    report = example.example_report(); approved = binding(report)
    if section == "repository":
        report[section]["baseline_sha256"]["service.py"] = "0" * 64
    elif section == "commands":
        command = {"id": "cmd-1", "returncode": 1}
        report["verification"]["execution_requested"] = True
        report[section].append(command)
        report["verification"]["agent_self_tests"].append(copy.deepcopy(command))
    elif section == "findings":
        report[section].append({"id": "f1", "remediation": {"disposition": {
            "current": True, "status": "needs_decision", "reason": "Owner decision needed", "files": {}}}})
    elif isinstance(report[section], list):
        report[section].append({"summary": "Changed source assessment"})
    else:
        report[section]["annotation"] = "new evidence"
    result = check_approval(report, approved)
    assert result["status"] == "changed" and section in result["changed_sections"]


def test_missing_malformed_and_nonapproval_fail_closed():
    report = example.example_report(); approved = binding(report)
    for section in tuple(report):
        partial = copy.deepcopy(report); del partial[section]
        result = check_approval(partial, approved)
        assert result["status"] == "missing_evidence" and not result["valid"]
    for malformed in (None, [], {"verification": []}):
        assert not check_approval(malformed, approved)["valid"]
    assert check_approval(report, None)["status"] == "missing_evidence"
    for section, key in (("standard", "text"), ("independent", "status")):
        partial = copy.deepcopy(report)
        if section == "standard": del partial[section]["review_requirements"][0][key]
        else: del partial[section]["after"][key]
        assert check_approval(partial, approved)["status"] == "missing_evidence"
    patched = example.scenarios()[1][1]
    del patched["changes"][0]["patch"]
    assert check_approval(patched, approved)["status"] == "missing_evidence"
    broken = copy.deepcopy(approved); broken["sections"]["commands"] = "0" * 64
    assert check_approval(report, broken)["status"] == "invalid_input"
    rejected = copy.deepcopy(approved); rejected["review"]["decision"] = "request_changes"
    assert check_approval(report, rejected)["status"] == "not_approved"
    with pytest.raises(ValueError):
        bind_approval(report, {"decision": "request_changes", "summary": "Rejected", "issues": []})


def test_static_gaps_remain_and_execution_requires_passing_evidence():
    report = example.example_report()
    report["clause_assessments"][0]["missing_evidence"] = ["Deployment behavior requires human review"]
    report["findings"] = [{"remediation": {"disposition": {"current": True,
        "status": "retained", "reason": "Compatibility requires an owner decision", "files": {}}}}]
    assert check_approval(report, binding(report))["scope"] == "source_review"
    for key, value in (("execution_requested", True), ("original_tests_unchanged", False),
                       ("status", "failed"), ("stale", True)):
        changed = copy.deepcopy(report); changed["verification"][key] = value
        with pytest.raises(ValueError): binding(changed)

    report["findings"][0]["remediation"]["disposition"]["status"] = "addressed"
    with pytest.raises(ValueError):
        binding(report)


def test_automated_approval_needs_current_host_results_and_explained_changes():
    report = example.example_report()
    report["input_profile"] = "html-form-labels"
    report["independent"]["after"]["status"] = "passed"
    v = report["verification"]
    v.update(method="automated", status="passed", execution_requested=True)
    command = {"id": "host-1", "arguments": ["-m", "unittest"], "returncode": 0,
               "stdout": "", "stderr": "Ran 1 test\nOK", "timed_out": False,
               "truncated": False, "cancelled": False}
    v["final_regression"] = {"status": "passed", "executor": "host", "project_command": command}
    report["changes"] = [{"file": "tests/test_service.py", "before_sha256": None,
                          "after_sha256": "a" * 64, "patch": "+def test_service(): ..."}]
    approved = binding(report)
    assert check_approval(report, approved)["valid"]
    unmarked = copy.deepcopy(report)
    del unmarked["verification"]["final_regression"]["executor"]
    with pytest.raises(ValueError, match="executor"):
        binding(unmarked)
    missing = check_approval(unmarked, approved)
    assert not missing["valid"] and missing["status"] == "missing_evidence"
    assert missing["fields"] == ["verification.final_regression.executor"]
    assert approval_blockers(unmarked, source_review=False, execution_enabled=True)
    for change in ({"integrity_status": "failed"}, {"execution_requested": False},
                   {"final_regression": {**v["final_regression"], "stale": True}},
                   {"final_regression": {**v["final_regression"], "executor": "agent"}}):
        invalid = {**report, "verification": {**v, **change}}
        with pytest.raises(ValueError):
            binding(invalid)
        assert not check_approval(invalid, approved)["valid"]

    report["changes"] = example.scenarios()[1][1]["changes"]
    with pytest.raises(ValueError):
        binding(report)
    del command["returncode"]
    result = check_approval(report, approved)
    assert result["status"] == "missing_evidence"
    assert result["fields"] == ["verification.final_regression.project_command.returncode"]


def test_existing_clauseguard_digest_contract_is_unchanged():
    report = example.example_report()
    facts = {"baseline": report["repository"]["baseline_sha256"], "standard": report["standard"],
        "clause_assessments": report["clause_assessments"], "changes": [], "commands": [],
        "verification": report["verification"], "findings": []}
    expected = hashlib.sha256(json.dumps(facts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    assert evidence_id(report) == expected
    reviewed = {"decision": "approve", "summary": "Read and approved", "issues": [], "snapshot_id": expected}
    binding_record = bind_approval(report, reviewed)
    report["generated_at"] = "later"; report["repository"]["files_reviewed"] = 99
    assert check_approval(report, binding_record)["valid"]
    swapped = copy.deepcopy(binding_record)
    swapped["review"]["snapshot_id"] = "0" * 64
    assert check_approval(report, swapped)["status"] == "invalid_input"
    report["standard"]["version"] = "2"
    assert check_approval(report, binding_record)["changed_sections"] == ["standard"]
    with pytest.raises(ValueError, match="stale"): bind_approval(report, reviewed)


async def exercise_handoff(report, approval, changed):
    from unittest.mock import patch

    from guarded_handoff import dispatch, handoff_agent
    from openjiuwen.core.single_agent.rail import AgentCallbackContext
    from openjiuwen.core.single_agent import create_agent_session

    inbox = []
    current = report

    async def lookup(session, review_id):
        if session.get_session_id() != "owner":
            return None
        if review_id == "unavailable":
            raise OSError("private storage details")
        assert review_id == "R1"
        return current, approval

    async with handoff_agent(lookup, inbox) as agent:
        owner = create_agent_session(session_id="owner", card=agent.card)
        other = create_agent_session(session_id="other", card=agent.card)
        call = {"review_id": "R1"}
        assert (await dispatch(agent, owner, "request_handoff", call))["queued"]
        assert (await dispatch(agent, other, "request_handoff", call))["blocked"]
        current = changed
        rejected = await dispatch(agent, owner, "request_handoff", call)
        assert rejected["blocked"] and "changes" in rejected["changed_sections"]
        # An SDK callback failure must not turn a rejected request into a queued handoff.
        for failure in (RuntimeError("private detail"), None):
            with patch.object(AgentCallbackContext, "request_force_finish", side_effect=failure) as finish:
                stopped = await dispatch(agent, owner, "request_handoff", call)
                finish.assert_called_once()
                assert inbox == ["R1"]
                assert stopped["blocked"] and stopped["status"] == "changed"
                assert "private detail" not in str(stopped)
        supplied = await dispatch(agent, owner, "request_handoff", {**call, "approval": approval})
        assert supplied["blocked"] and supplied["status"] == "invalid_input"
        outage = await dispatch(agent, owner, "request_handoff", {"review_id": "unavailable"})
        assert outage["blocked"] and "private storage details" not in str(outage)
        assert inbox == ["R1"]
    assert agent.find_rail_by_name("EvidenceApprovalRail") is None
    assert agent.ability_manager.get("check_evidence_approval") is None


def test_actual_automated_report_and_patch_disposition(workspace, monkeypatch):
    from clauseguard.collaboration import Collaboration
    from support import PAGE, finding, patch, read_review
    team = Collaboration(workspace); team.begin("inspector", 1)
    team.invoke("inspector", "record_finding", {"finding": finding()})
    patch(workspace)
    workspace.record_disposition("CG-001", "addressed", "Label associations and regression tests.", [PAGE, "test_labels.py"])
    team.begin("reviewer", 1); read_review(team)
    review = team.submit_review("approve", "Observed actual source, patch and independent test execution.", [])
    report = team.decorate(workspace.build_report())
    approval = bind_approval(report, review)
    assert check_approval(report, approval)["valid"]
    changed = copy.deepcopy(report)
    changed["changes"][0]["after_sha256"] = "0" * 64
    assert check_approval(changed, approval)["status"] == "changed"
    with pytest.raises(ValueError): binding(changed)
    monkeypatch.syspath_prepend(str(Path(SPEC.origin).parent))
    asyncio.run(exercise_handoff(report, approval, changed))
    del report["verification"]["final_regression"]["command"]
    assert check_approval(report, approval)["status"] == "missing_evidence"
