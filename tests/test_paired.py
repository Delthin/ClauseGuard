"""Behavior evidence must survive review, not be inferred from two green test runs."""
import json
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from clauseguard.autonomous import AutonomousWorkspace
from clauseguard.collaboration import Collaboration
from clauseguard.paired import compare_tests, clause_coverage
from clauseguard.projects import prepare_repository
from clauseguard.reporting import write_report
from clauseguard.sandbox import sandbox_status
from clauseguard.server import create_app
from test_source_review import read_all


def test_coverage_keeps_unassessed_and_missing_obligations_separate():
    report = {"findings":[], "standard":{"review_requirements":[{"id":str(n),"title":str(n)} for n in range(3)]},
              "clause_assessments":[{"requirement_id":"0", "applicability":"needs_context", "missing_evidence":["currency"]},
                                    {"requirement_id":"1", "applicability":"applicable"}]}
    rows = clause_coverage(report)
    assert [x["status"] for x in rows] == ["待补证", "仅源码证据", "尚未审查"]
    assert rows[0]["missing"] == ["currency"]


@pytest.mark.skipif(not sandbox_status()["available"], reason="requires Seatbelt")
def test_demo_executes_both_versions_without_changing_replay(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        cfg = client.get("/api/config").json()
        url = "/api/cases/" + cfg["default_case"] + "/compare"
        assert client.post(url, json={}).status_code == 422
        assert client.post(url, json={"confirmed": True, "source": "injected"}).status_code == 422
        data = client.post(url, json={"confirmed": True}).json()
        rows = data["paired"]["database"]["cases"]
        assert {x["action"] for x in rows if not x["before_match"]} == {"sync_edit", "sync_cancel", "mixed"}
        assert len(rows) == 8 and all(x["after_match"] for x in rows)
        assert data["coverage"][0]["reproduced"] == 3
        assert client.get("/api/runs/latest").status_code == 404


@pytest.mark.skipif(not sandbox_status()["available"], reason="requires Seatbelt")
def test_confirmation_adoption_recheck_and_drift(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    old = "rate = 3\n"
    (root / "fees.py").write_text(old)
    (root / "tests.py").write_text("import unittest, fees\nclass Old(unittest.TestCase):\n def test_positive(self): self.assertGreater(fees.rate, 0)\n")
    output = tmp_path / "output"
    _, bundle, _ = prepare_repository({"path":str(root), "profile":"source-review",
        "requirements_document":{"title":"Rates", "version":"1", "text":"Fees must be exactly 2."},
        "project_test_command":"python -m unittest tests -v"}, output / "_inputs",output / "_projects")
    run_id = "e" * 32
    run = output / run_id
    engine = AutonomousWorkspace(bundle["case"]["id"],run,bundle=bundle)
    engine.prepare()
    engine.record_clause_assessment("DOC-001","applicable","Rate is too high.",
        [{"file":"fees.py","line_start":1,"line_end":1}],[])
    engine.record_finding({"requirement_id":"DOC-001","title":"Excess fee", "severity":"high",
        "file":"fees.py", "line_start":1, "line_end":1, "explanation":"The rate is 3.", "remediation":"Use 2."})
    engine.replace_text("fees.py","rate = 3", "rate = 2")
    tests = ("import unittest, fees\nclass Rates(unittest.TestCase):\n"
             " def test_exact(self): self.assertEqual(fees.rate, 2)\n"
             " def test_number(self): self.assertIsInstance(fees.rate, int)\n")
    engine.write_file("test_rates.py",tests)
    engine.record_disposition("CG-001","addressed","Updated fee and covered it.",["fees.py","test_rates.py"])
    paired = engine.finalize()["final_regression"]["paired"]
    assert (paired["before_passed"],paired["after_passed"],paired["reproduced"]) == (1,2,1)
    team = Collaboration(engine); team.begin("reviewer",1)
    for section in ("audit","changes","verification","commands"):
        read_all(team,"reviewer","read_evidence",section=section)
    for path in ("standard.json","fees.py","test_rates.py"):
        read_all(team,"reviewer","read_file",path=path)
    read_all(team,"reviewer","read_baseline",path="fees.py")
    team.submit_review("approve","Rate validated.",[])
    report = team.decorate(engine.build_report())
    assert report["clause_coverage"][0]["reproduced"] == 1
    report["agent"] = {"mode":"live", "completed":True, "model":"fixture"}
    write_report(report,run)
    (run/"state.json").write_text(json.dumps({"id":run_id,"case_id":bundle["case"]["id"],
        "mode":"live","status":"completed", "created_at":report["generated_at"], "events":[]}))
    with TestClient(create_app(output)) as client:
        url = "/api/runs/" + run_id
        adopt = url + "/adoption"; retest = url + "/retained"
        assert client.get(retest).status_code == 409
        preview = client.get(adopt).json()
        response = client.post(adopt, json={"digest":preview["digest"],"confirmed":True,"files":["fees.py","test_rates.py"]})
        assert response.status_code == 200, response.text
        version = client.get(retest).json()
        assert client.post(retest,json={"digest":version["digest"]}).status_code == 422
        payload = {"digest":version["digest"],"confirmed":True}
        assert client.post(retest,json=payload).json()["passed"] == 2
        (root/"fees.py").write_text(old)
        assert client.post(retest,json=payload).status_code == 409
        payload["digest"] = client.get(retest).json()["digest"]
        result = client.post(retest,json=payload).json()
        assert result["passed"] == 1 and (root/"fees.py").read_text() == old
        assert client.get(adopt).json()["last_check"] == result
        (root/"test_rates.py").write_text("# replaced by another change")
        assert client.get(retest).status_code == 409


@pytest.mark.skipif(not sandbox_status()["available"], reason="requires Seatbelt")
def test_no_execution_error_or_skipped_case_is_counted_as_a_fix(tmp_path):
    baseline = {"item.py":b"rate=1\n"}
    for test in (b"raise ImportError('unavailable')", b"import unittest\nclass T(unittest.TestCase):\n @unittest.skip('skip')\n def test_it(self): pass\n"):
        with pytest.raises(ValueError):
            compare_tests(tmp_path,baseline, {**baseline,"test_item.py":test},"python")


@pytest.mark.skipif(not sandbox_status()["available"] or not shutil.which("node"), reason="requires Node and Seatbelt")
def test_node_comparison_recognizes_assertion_failures(tmp_path):
    case = b"const test=require('node:test');const a=require('node:assert/strict');test('amount',()=>a.equal(require('./bill.js'), 2));"
    results = compare_tests(tmp_path,{"bill.js":b"module.exports = 1"},
        {"bill.js":b"module.exports = 2", "bill.test.js":case}, "node")
    assert results["reproduced"] == 1
