"""openJiuwen registration; the evidence checker itself is SDK-independent."""
from openjiuwen.core.foundation.tool import Tool, ToolCard

from ..core import check_approval


class EvidenceReviewTool(Tool):
    def __init__(self) -> None:
        super().__init__(ToolCard(
            id="check_evidence_approval", name="check_evidence_approval",
            description="只读核对批准与当前证据。仅 valid=true 表示批准仍适用；否则按 changed_sections 或 fields 定位变化或缺失，不得采纳补丁。",
            input_params={
                "type": "object",
                "properties": {
                    "report": {"type": "object", "description": "由可信宿主提供的当前完整证据快照"},
                    "approval": {"type": ["object", "null"], "description": "由可信宿主保存的 evidence-bound-review/1 批准绑定"},
                },
                "required": ["report", "approval"], "additionalProperties": False,
            },
        ))

    async def invoke(self, inputs, **kwargs):
        if type(inputs) is not dict or set(inputs) != {"report", "approval"}:
            return {"success": False, "status": "invalid_input", "valid": False,
                    "reasons": ["输入必须且只能包含 report 和 approval"]}
        return check_approval(inputs["report"], inputs["approval"])

    async def stream(self, inputs, **kwargs):
        yield await self.invoke(inputs, **kwargs)
