"""Permission and evidence gates over the current static-form workflow."""
import pytest
from clauseguard.collaboration import Collaboration, evidence_id
from support import PAGE, finding, patch, read_review

def test_large_handoff_fits_pages_and_requires_every_page(workspace):
    import json
    from clauseguard.sandbox import OUTPUT_LIMIT
    team=Collaboration(workspace);team.begin("inspector",1)
    for i in range(5):
        item=finding();item["title"]="x"*7000+str(i);team.invoke("inspector","record_finding",{"finding":item})
    team.begin("repairer",1);offset=0;pages=0
    while True:
        result=team.invoke("repairer","read_evidence",{"section":"audit","offset":offset})
        assert not result.get("truncated") and len(json.dumps(result,ensure_ascii=False).encode())<=OUTPUT_LIMIT
        pages+=1
        if result["next_offset"] is None:break
        assert "audit" not in team.evidence_reads;offset=result["next_offset"]
    assert pages>1 and "audit" in team.evidence_reads

def test_zero_findings_handoff_pages_all_clause_evidence(workspace, monkeypatch):
    import json
    from clauseguard.sandbox import OUTPUT_LIMIT
    report = workspace.build_report()
    report["clause_assessments"] = [
        {"requirement_id": f"DOC-{i}", "sources": [{"file": PAGE, "snippet": "x" * 1500} for _ in range(8)]}
        for i in range(4)
    ]
    monkeypatch.setattr(workspace, "build_report", lambda: report)
    team = Collaboration(workspace); team.begin("repairer", 1)
    offset = 0; observed = []
    while True:
        result = team.invoke("repairer", "read_evidence", {"section": "audit", "offset": offset})
        assert not result.get("error") and len(json.dumps(result, ensure_ascii=False).encode()) <= OUTPUT_LIMIT
        assert result["total_findings"] == 0 and result["total_clauses"] == 4
        observed.extend(item["requirement_id"] for item in result["clause_assessments"])
        if result["next_offset"] is None: break
        assert "audit" not in team.evidence_reads
        offset = result["next_offset"]
    assert observed == [f"DOC-{i}" for i in range(4)] and "audit" in team.evidence_reads

def test_file_pagination_exposes_actual_unread_lines(workspace):
    team=Collaboration(workspace);team.begin("inspector",1)
    first=team.invoke("inspector","read_file",{"path":"standard.json","limit":1})
    assert first["next_offset"]==first["next_unread_offset"]==2 and not first["file_complete"]
    last=team.invoke("inspector","read_file",{"path":"standard.json","offset":2})
    assert last["next_unread_offset"] is None and last["file_complete"] and "standard.json" in team.reads
    workspace.write_file("long_source.py", ("x" * 32 + chr(10)) * 900)
    page = team.invoke("inspector", "read_file", {"path":"long_source.py"})
    assert len(page["lines"]) == 512 and page["next_unread_offset"] == 513
    large = team.invoke("inspector", "read_file", {"path":"long_source.py", "limit":1024})
    assert len(large["content"].encode()) <= 32 * 1024 and not large["file_complete"]
    end = team.invoke("inspector", "read_file", {"path":"long_source.py", "offset":large["next_offset"]})
    assert end["file_complete"] and end["next_unread_offset"] is None

def test_role_permissions_are_enforced(workspace):
    team = Collaboration(workspace); team.begin('inspector', 1)
    with pytest.raises(PermissionError): team.invoke('inspector', 'write_file', {'path': PAGE, 'content': ''})
    with pytest.raises(PermissionError): team.invoke('repairer', 'read_file', {'path': PAGE})
    team.invoke('inspector', 'record_finding', {'finding': finding()})
    assert len(workspace.build_report()['findings']) == 1

def test_baseline_is_immutable_and_standard_changes_bind_review(workspace):
    original = workspace.read_baseline(PAGE)['content']
    patch(workspace)
    assert workspace.read_baseline(PAGE)['content'] == original
    report = workspace.build_report(); before = evidence_id(report)
    report['standard']['version'] = 'different source version'
    assert evidence_id(report) != before

def test_review_needs_reads_current_acceptance_and_all_tests(workspace):
    team = Collaboration(workspace); team.begin('inspector', 1)
    team.invoke('inspector', 'record_finding', {'finding': finding()})
    patch(workspace)
    workspace.record_disposition('CG-001', 'addressed', 'Label associations and regression tests.', [PAGE, 'test_labels.py'])
    team.begin('reviewer', 1)
    with pytest.raises(ValueError): team.submit_review('approve', 'Unread evidence.', [])
    read_review(team)
    assert team.submit_review('approve', 'Observed source, patch and host execution.', [])['decision'] == 'approve'
    workspace.write_file('test_extra.py', 'extra = True')
    assert team.review_status(workspace.build_report()) == 'pending'
    assert team.decorate(workspace.build_report())['outcome'] != 'verified'

def test_dispositions_distinguish_same_file_and_cross_file_changes(workspace):
    workspace.record_finding(finding())
    second = finding(); second["title"] = "A second unresolved control"
    workspace.record_finding(second)
    workspace.write_file(PAGE, workspace._baseline[PAGE].decode() + "\n")
    workspace.record_disposition("CG-001", "addressed", "First control only.", [PAGE])
    workspace.record_disposition("CG-002", "needs_decision", "Second control needs a product decision.", [])
    report = workspace.build_report()
    assert [f["remediation"]["applied"] for f in report["findings"]] == [True, False]
    assert report["summary"]["patched"] == 1 and not report["findings"][1]["remediation"]["patch"]
    workspace.write_file("caller.js", "labelControl();")
    workspace.record_disposition("CG-001", "addressed", "Implementation and caller are related.", [PAGE, "caller.js"])
    assert workspace.build_report()["findings"][0]["remediation"]["changed_files"] == [PAGE, "caller.js"]
    workspace.write_file("caller.js", "changedAgain();")
    assert not workspace.build_report()["findings"][0]["remediation"]["applied"]

def test_empty_pages_and_search_cannot_replace_source_reads(workspace):
    patch(workspace); team = Collaboration(workspace); team.begin('reviewer', 1)
    for section in ('audit', 'changes', 'verification', 'commands'): team.invoke('reviewer', 'read_evidence', {'section': section})
    team.invoke('reviewer', 'read_file', {'path': 'standard.json'})
    team.invoke('reviewer', 'read_file', {'path': PAGE, 'offset': 10000})
    team.invoke('reviewer', 'search_text', {'query': 'label', 'path': PAGE})
    with pytest.raises(ValueError): team.submit_review('approve', 'Incomplete source.', [])

def test_final_test_failure_cannot_be_approved(workspace):
    patch(workspace)
    workspace.write_file('test_failure.py', 'import unittest' + chr(10) + 'class Failure(unittest.TestCase):' + chr(10) + '    def test_failure(self): self.fail("observed failure")')
    result = workspace.finalize(); assert result['status'] == 'passed' and result['final_regression']['status'] == 'failed'
    team = Collaboration(workspace); team.begin('reviewer', 1); read_review(team)
    with pytest.raises(ValueError): team.submit_review('approve', 'Tests failed.', [])

def test_report_cannot_invent_findings_or_commands(workspace):
    team = Collaboration(workspace); team.begin('inspector', 1)
    team.invoke('inspector', 'record_finding', {'finding': finding()})
    team.begin('reporter', 1)
    for section in ('audit', 'verification', 'review'): team.invoke('reporter', 'read_evidence', {'section': section})
    with pytest.raises(ValueError): team.submit_report('Summary', 'Scope', [], ['Finite scope'])
    with pytest.raises(ValueError): team.submit_report('Summary', 'Scope', [{'finding_id': 'CG-001', 'explanation': 'Explanation', 'command_ids': ['invented']}], ['Finite scope'])
