"""Recheck host-owned evidence before a configured openJiuwen handoff."""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from openjiuwen.core.runner.callback import AbortError
from openjiuwen.harness.rails.base import DeepAgentRail

from ..core import check_approval


EvidenceReader = Callable[[Any, str], Awaitable[tuple[dict, dict | None] | None]]


class EvidenceApprovalRail(DeepAgentRail):
    """Guard explicitly registered, review_id-only tools on this agent."""

    def __init__(self) -> None:
        super().__init__()
        self._readers: dict[str, EvidenceReader] = {}

    def protect(self, tool_name: str, read_evidence: EvidenceReader) -> None:
        """The host reader authorizes this session and reads this exact review."""
        if not tool_name.strip() or not callable(read_evidence):
            raise ValueError("Expected a tool name and an evidence reader")
        self._readers[tool_name] = read_evidence

    def uninit(self, agent) -> None:
        self._readers.clear()

    async def before_tool_call(self, ctx) -> None:
        reader = self._readers.get(ctx.inputs.tool_name)
        if reader is None:
            return

        args = ctx.inputs.tool_args
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, RecursionError):
                args = None
        if (not isinstance(args, dict) or set(args) != {"review_id"}
                or not isinstance(args["review_id"], str) or not args["review_id"].strip()):
            self._stop(ctx, "invalid_input", "交接只接受宿主分配的审查编号 review_id。")
            return

        try:
            evidence = await reader(ctx.session, args["review_id"])
            if evidence is not None:
                report, approval = evidence
                result = check_approval(report, approval)
        except Exception:
            self._stop(ctx, "missing_evidence", "无法核对宿主记录，请先恢复证据读取。")
            return
        if evidence is None:
            self._stop(ctx, "missing_evidence", "当前会话没有可用的审查记录。")
        elif not result["valid"]:
            self._stop(ctx, result["status"], "；".join(result["reasons"]),
                       **{k: result[k] for k in ("fields", "changed_sections") if k in result})

    @staticmethod
    def _stop(ctx, status: str, reason: str, **details) -> None:
        receipt = {
            "result_type": "answer", "output": f"已停止交接。{reason}",
            "blocked": True, "status": status, **details,
        }
        try:
            ctx.request_force_finish(receipt)
            stopped = ctx.has_force_finish_request
        except Exception:
            stopped = False
        if not stopped:
            # The SDK can log ordinary callback errors and proceed. AbortError stops dispatch.
            ctx.inputs.tool_result = receipt
            raise AbortError(reason=receipt["output"]) from None
