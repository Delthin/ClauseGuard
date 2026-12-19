"""Reusable evidence-bound approval checks, without ClauseGuard or an SDK."""
from .core import bind_approval, check_approval

__all__ = ["bind_approval", "check_approval"]
