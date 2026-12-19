"""A real deterministic openJiuwen Agent calls the plugin through Runner."""
import asyncio
import json
from importlib.metadata import version

from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard, BaseAgent
from clauseguard_evidence.tools.review_tool import EvidenceReviewTool
from standalone import scenarios


class ApprovalAgent(BaseAgent):
    """Host-provided evidence enters directly; an LLM cannot replace these facts."""
    def configure(self, config):
        self._config = config
        return self

    async def invoke(self, inputs, session=None):
        tool = Runner.resource_mgr.get_tool("check_evidence_approval", session=session)
        return await tool.invoke({"report": inputs["report"], "approval": inputs["approval"]})

    async def stream(self, inputs, session=None, stream_modes=None):
        yield await self.invoke(inputs, session)


async def main():
    tool = EvidenceReviewTool()
    Runner.resource_mgr.add_tool(tool)
    agent = ApprovalAgent(AgentCard(id="evidence-review-example", description="Check host-owned approval evidence"))
    agent.ability_manager.add(tool.card)
    try:
        for expected, report, approval in scenarios():
            result = await Runner.run_agent(agent, {"report": report, "approval": approval,
                                                   "conversation_id": "evidence-example-" + expected})
            assert result["status"] == expected, result
            print(json.dumps({"sdk": version("openjiuwen"), "agent": agent.card.id,
                "tool": tool.card.name, "result": result}, ensure_ascii=False))
    finally:
        Runner.resource_mgr.remove_tool(tool.card.id)
        await Runner.stop()


if __name__ == "__main__":
    asyncio.run(main())
