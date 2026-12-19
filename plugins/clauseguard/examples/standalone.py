"""Small synthetic source-review example; no code execution or model calls."""
import copy
import hashlib
import json

from clauseguard_evidence import bind_approval, check_approval


def example_report():
    source = b"enabled = True\n"
    return {
        "repository": {"baseline_sha256": {"service.py": hashlib.sha256(source).hexdigest()}},
        "standard": {"name": "Service policy", "version": "1",
                     "review_requirements": [{"id": "DOC-001", "text": "Keep the service enabled."}]},
        "input_profile": "source-review",
        "clause_assessments": [{"requirement_id": "DOC-001", "sources": [{"file": "service.py",
            "line_start": 1, "line_end": 1}], "summary": "The source enables the service.", "missing_evidence": []}],
        "changes": [], "commands": [], "findings": [],
        "verification": {"method": "source-review", "status": "not_run",
            "integrity_status": "passed", "execution_requested": False,
            "stale": False, "original_tests_unchanged": True,
            "agent_self_tests": [], "final_regression": {"status": "not_run"}},
        "independent": {"before": {"status": "not_run"}, "after": {"status": "not_run"}},
    }


def scenarios():
    report = example_report()
    # The host records this illustrative independent decision once, at approval time.
    review = {"decision": "approve", "summary": "Source reviewed; runtime was not executed.", "issues": []}
    approval = bind_approval(report, review)
    changed = copy.deepcopy(report)
    changed["changes"] = [{"file": "service.py",
        "before_sha256": report["repository"]["baseline_sha256"]["service.py"],
        "after_sha256": hashlib.sha256(b"enabled = False\n").hexdigest(),
        "patch": "-enabled = True\n+enabled = False\n"}]
    missing = copy.deepcopy(report)
    del missing["verification"]["final_regression"]
    return [("valid", report, approval), ("changed", changed, approval),
            ("missing_evidence", missing, approval)]


if __name__ == "__main__":
    for expected, report, approval in scenarios():
        result = check_approval(report, approval)
        assert result["status"] == expected, result
        print(json.dumps(result, ensure_ascii=False))
