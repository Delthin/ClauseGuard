"""Load the plugin into a real DeepAgent and exercise an in-memory human review queue."""
import asyncio
import copy
import hashlib
import json
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard, create_agent_session
from openjiuwen.core.single_agent.rail import AgentCallbackContext
from openjiuwen.harness import DeepAgent, DeepAgentConfig
from openjiuwen.harness.rails import SkillUseRail

from clauseguard_evidence import bind_approval


def reviewed_patch():
    """Teaching data: the reviewed patch enables the service."""
    from standalone import example_report

    report = example_report()
    before = hashlib.sha256(b"enabled = False\n").hexdigest()
    after = report["repository"]["baseline_sha256"]["service.py"]
    report["repository"]["baseline_sha256"]["service.py"] = before
    report["clause_assessments"][0]["summary"] = "The service starts disabled."
    report["changes"] = [{"file": "service.py", "before_sha256": before, "after_sha256": after,
                          "patch": "-enabled = False\n+enabled = True\n"}]
    report["findings"] = [{"id": "CG-001", "remediation": {"disposition": {
        "status": "addressed", "current": True, "reason": "Enable the service at startup.",
        "files": {"service.py": after}}}}]
    review = {"decision": "approve", "summary": "Checked the startup default.", "issues": []}
    return report, bind_approval(report, review)


@asynccontextmanager
async def handoff_agent(lookup, inbox):
    skills = SkillUseRail(skills_dir=[], include_tools=False)
    agent = DeepAgent(AgentCard(id=f"handoff-{uuid4().hex}", description="Queue a patch for human review"))
    agent.configure(DeepAgentConfig(rails=[skills], auto_create_workspace=False))
    plugin = await agent.load_plugin(str(Path(__file__).resolve().parents[1]))

    async def request_handoff(review_id):
        inbox.append(review_id)
        return {"queued": True, "review_id": review_id}

    name = "request_handoff"
    card = ToolCard(id=name, name=name, description="Send one review to the human inbox",
                    input_params={"type": "object", "properties": {"review_id": {"type": "string"}},
                                  "required": ["review_id"], "additionalProperties": False})
    try:
        rail = agent.find_rail_by_name("EvidenceApprovalRail")
        rail.protect(card.name, lookup)
        agent.ability_manager.add_ability(card, LocalFunction(card, request_handoff))
        assert "review-approval" in {s.name for s in skills.skills_meta}
        yield agent
    finally:
        agent.ability_manager.remove_ability(name)
        await agent.unload_extension(plugin)


async def dispatch(agent, session, name, args):
    ctx = AgentCallbackContext(agent=agent.react_agent, session=session)
    call = ToolCall(id=uuid4().hex, name=name, type="function", arguments=json.dumps(args))
    ((result, _),) = await agent.ability_manager.execute(ctx, call, session=session)
    return result


async def run():
    inbox = []
    report, approval = reviewed_patch()
    current = copy.deepcopy(report)

    async def lookup(caller, review_id):
        if caller.get_session_id() == "owner" and review_id == "R1":
            return current, approval
        return None

    async with handoff_agent(lookup, inbox) as agent:
        session = create_agent_session(session_id="owner", card=agent.card)
        result = await dispatch(agent, session, "check_evidence_approval",
                                {"report": current, "approval": approval})
        assert result["valid"] is True
        rows = []
        for case in ("valid", "changed", "missing_evidence"):
            if case == "changed":
                current["changes"][0].update(patch="-enabled = False\n+enabled = 1\n",
                                             after_sha256=hashlib.sha256(b"enabled = 1\n").hexdigest())
            elif case == "missing_evidence":
                current = copy.deepcopy(report)
                del current["verification"]["final_regression"]
            count = len(inbox)
            receipt = await dispatch(agent, session, "request_handoff", {"review_id": "R1"})
            executed = len(inbox) - count
            assert executed == (1 if case == "valid" else 0)
            if executed:
                assert receipt == {"queued": True, "review_id": "R1"}
            else:
                assert receipt["blocked"] and receipt["status"] == case
            rows.append({"sdk": version("openjiuwen"), "case": case, "tool": "request_handoff",
                         "executions": executed, "receipt": receipt})
        return rows


async def main():
    try:
        for row in await run():
            print(json.dumps(row, ensure_ascii=False))
    finally:
        await Runner.stop()


if __name__ == "__main__":
    asyncio.run(main())
