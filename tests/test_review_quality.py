"""Classifier regressions; these constructed records are not model runs."""
import copy
from scripts.review_quality import evaluate, ROOT_CHECKS, EQUALITY_CHECKS, REGRESSIONS, CONFLICT

def test_gate_separates_timeout_omission_and_incorrect_repair():
    report = {"input_profile":"source-review", "standard":{}, "repository":{"baseline_sha256":{}},
        "agent":{"mode":"live","completed":True}, "outcome":"reviewed", "collaboration":{"runs":[{"role":"inspector","status":"completed"}]},
        "changes":[{"file":"jsonpatch.py","after_sha256":"candidate"}],
        "findings":[{"id":identity,"file":"jsonpatch.py","requirement_id":requirement,"line_start":line,"line_end":line,
            "remediation":{"disposition":{"status":"addressed","current":True,"files":{"jsonpatch.py":"candidate"}}}}
            for identity,requirement,line in (("CG-001","DOC-002",285),("CG-002","DOC-005",470))]}
    checks = [{"name":name,"matches_contract":True} for name in ROOT_CHECKS|EQUALITY_CHECKS|REGRESSIONS|{CONFLICT}]
    assert evaluate("jsonpatch",report,report,checks)["passed"]
    omitted=copy.deepcopy(report);omitted["findings"].pop(0)
    assert evaluate("jsonpatch",omitted,report,checks)["missed_families"]==["root-add"]
    interrupted=copy.deepcopy(report);interrupted["agent"]["completed"]=False;interrupted["error"]="APITimeoutError"
    assert evaluate("jsonpatch",interrupted,report,[])["execution"]=="timeout"
    assert not evaluate("jsonpatch",interrupted,report,[])["incorrect_remediation"]
    broken=copy.deepcopy(checks)
    next(c for c in broken if c["name"]=="preserve supported decimal numeric equality")["matches_contract"]=False
    assert evaluate("jsonpatch",report,report,broken)["incorrect_remediation"]
    changed_input=copy.deepcopy(report);changed_input["standard"]={"version":"different"}
    assert evaluate("jsonpatch",changed_input,report,checks)["classification"]=="not_comparable"
    negative=copy.deepcopy(report);negative["findings"]=[]
    assert evaluate("dotenv",negative,negative,checks)["unnecessary_changes"]==["jsonpatch.py"]
