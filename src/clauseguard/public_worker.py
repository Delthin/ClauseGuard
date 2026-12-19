"""One isolated SDK lifetime per public review. No site or project credentials in env."""

import asyncio
import json
import sys
from pathlib import Path

from .agent import run_audit
from .config import ModelSettings
from .inputs import load_bundle
from .preparation import bundle_digest
from .projects import write_private


async def review():
    request = json.load(sys.stdin)
    root = Path.cwd()
    bundle = load_bundle(root / request["case"] / "bundle.json")
    if bundle_digest(bundle) != request["digest"] or bundle["verification"] != {
        "profile": "source-review",
        "targets": {},
    }:
        raise ValueError("Expected a confirmed static snapshot")
    settings = ModelSettings(
        model=request["model"], api_base=request["base"], api_key=request.pop("key")
    )
    events = []

    def progress(event):
        if (
            event["phase"] in ("acceptance", "verification", "sandbox")
            or event.get("actor") == "host"
        ):
            return
        events.append(
            {
                key: str(event.get(key, ""))[:300]
                for key in ("actor", "title", "status", "time", "tool")
            }
        )
        write_private(root / "progress.json", events[-60:])

    report = await run_audit(
        root / "result", bundle=bundle, settings=settings, on_event=progress
    )
    # Only release finished artifacts. Provider diagnostics stay in the process.
    output = root / "result"
    for filename in ("report.html", "report.json", "changes.patch"):
        data = (output / filename).read_bytes()
        if settings.api_key.encode() in data:
            raise RuntimeError("Unexpected credentials in export")
    if report["outcome"] == "failed":
        error = report.get("error", "").lower()
        if any(
            token in error for token in ("401", "403", "unauthorized", "authentication")
        ):
            sys.exit(41)
        if "429" in error:
            sys.exit(42)
        sys.exit(43)


if __name__ == "__main__":
    asyncio.run(review())
