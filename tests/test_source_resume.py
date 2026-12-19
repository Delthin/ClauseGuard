"""Resume real saved source state without replaying completed roles or writes."""
import asyncio
import json
import subprocess
from clauseguard.agent import run_audit
from clauseguard.projects import prepare_repository
from support import SETTINGS, install_sdk

def test_resume_report_failure_reuses_approved_patch_and_rejects_stale_workspace(tmp_path, monkeypatch):
    root = tmp_path / "project"; root.mkdir()
    (root / "handler.py").write_text("print(secret)" + chr(10))
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    _, bundle, _ = prepare_repository({"path": str(root), "profile": "source-review",
        "requirements_document": {"title": "Policy", "version": "1", "text": chr(10).join(["# Logging", "Never log secrets.", "# Interface", "Keep the print operation."])}},
        tmp_path / "inputs", tmp_path / "projects")
    calls = []; fail_report = True; revising = False
    async def script(role, attempt, tools):
        calls.append(role)
        async def read(tool, **args):
            offset = 1 if tool in {"read_file", "read_baseline"} else 0
            while True:
                result = await tools[tool](**args, offset=offset)
                assert not result.get("error"), result
                offset = result.get("next_offset")
                if offset is None: break
        if role == "inspector":
            requirement = "DOC-001" if calls.count("inspector") == 1 else "DOC-002"
            if requirement == "DOC-001":
                await read("read_file", path="standard.json"); await read("read_file", path="handler.py")
            await tools["record_clause_assessment"](requirement_id=requirement, applicability="applicable",
                summary="The secret reaches print.", sources=[{"file":"handler.py","line_start":1,"line_end":1}], missing_evidence=[])
            if requirement == "DOC-002": return
            await tools["record_finding"](finding={"requirement_id":"DOC-001","title":"Secret logging","severity":"high",
                "file":"handler.py","line_start":1,"line_end":1,"explanation":"print receives secret.","remediation":"Log a constant."})
        elif role == "repairer":
            await read("read_evidence", section="audit")
            result = await tools["replace_text"](path="handler.py", old_text="print(1)" if revising else "print(secret)", new_text="print(2)" if revising else "print(1)")
            assert not result.get("error"), result
            assert not (await tools["record_disposition"](finding_id="CG-001", status="addressed", summary="Remove secret logging.", changed_files=["handler.py"])).get("error")
        elif role == "reviewer":
            for section in ("audit", "changes", "verification", "commands"): await read("read_evidence", section=section)
            for path in ("standard.json", "handler.py"): await read("read_file", path=path)
            await read("read_baseline", path="handler.py")
            assert not (await tools["submit_review"](decision="approve", summary="The patch removes secret logging.", issues=[])).get("error")
        else:
            if fail_report: raise TimeoutError("Simulated provider failure")
            for section in ("audit", "verification", "review"): await read("read_evidence", section=section)
            assert not (await tools["submit_report"](summary="Secret logging removed.", scope="Selected handler.",
                findings=[{"finding_id":"CG-001","explanation":"Constant logging replaces the secret.","command_ids":[]}],
                limitations=["Source review."])).get("error")
    runner = install_sdk(monkeypatch, script, source_review=True)
    invoke = runner.run_agent
    async def observed(agent, inputs):
        if revising: assert "Use constant 2" in inputs["query"]
        return await invoke(agent, inputs)
    runner.run_agent = staticmethod(observed)
    first = tmp_path / "first"
    failed = asyncio.run(run_audit(first, bundle=bundle, settings=SETTINGS))
    assert failed["outcome"] == "failed" and failed["collaboration"]["review_status"] == "approve"
    assert calls.count("inspector") == 2 and len(failed["clause_assessments"]) == 2
    checkpoint = (first / "checkpoint.json").read_bytes()
    (first / "report.json").write_text("{}")
    original = (first / "report.json").read_bytes()
    calls.clear(); fail_report = False
    resumed = asyncio.run(run_audit(tmp_path / "next", bundle=bundle, settings=SETTINGS, resume_from=first))
    assert calls == ["reporter"] and resumed["outcome"] == "reviewed"
    assert len(resumed["continuation"]["reused_stages"]) == 3
    assert resumed["agent"]["tools_called"] == 4
    assert resumed["continuation"]["inherited_tools_called"] == failed["agent"]["tools_called"]
    assert (first / "report.json").read_bytes() == original
    assert (first / "checkpoint.json").read_bytes() == checkpoint
    assert (root / "handler.py").read_text() == "print(secret)" + chr(10)
    assert (tmp_path / "next/workspace/handler.py").read_text() == "print(1)" + chr(10)
    calls.clear(); revising = True; fail_report = True
    feedback = [{"requirement_id":"DOC-001", "reason":"Use constant 2"}]
    revised = asyncio.run(run_audit(tmp_path / "revised", bundle=bundle, settings=SETTINGS,
        resume_from=tmp_path / "next", review_feedback=feedback))
    assert calls == ["repairer", "reviewer", "reporter"] and revised["outcome"] == "failed"
    assert revised["continuation"]["review_feedback"] == feedback
    calls.clear(); fail_report = False
    final = asyncio.run(run_audit(tmp_path / "final", bundle=bundle, settings=SETTINGS,
        resume_from=tmp_path / "revised", review_feedback=feedback))
    assert calls == ["reporter"] and final["outcome"] == "reviewed"
    assert (tmp_path / "revised/workspace/handler.py").read_text() == "print(2)" + chr(10)
    (first / "workspace/handler.py").write_text("changed after checkpoint" + chr(10))
    stale = asyncio.run(run_audit(tmp_path / "stale", bundle=bundle, settings=SETTINGS, resume_from=first))
    assert stale["outcome"] == "failed" and "工作区与报告不一致" in stale["error"]
