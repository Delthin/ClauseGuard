"""Write real, escaped, self-contained report artifacts."""
import json
import re
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markdown_it import MarkdownIt
from markupsafe import Markup
from .config import PACKAGE_ROOT

_PATH_COMPONENT = r"""[^/\s"'<>\x60]+"""
_VOLUME_PREFIX = rf"/Volumes/{_PATH_COMPONENT}/"
_WORKSPACE_PATH = re.compile(rf"{_VOLUME_PREFIX}(?:{_PATH_COMPONENT}/)*?workspace/")
_PROJECT_PATH = re.compile(
    rf"{_VOLUME_PREFIX}(?:projects/{_PATH_COMPONENT}/|(?:{_PATH_COMPONENT}/)*?repo/)?"
)
_USER_PATH = re.compile(rf"/Users/{_PATH_COMPONENT}/")


def safe_url(value: object) -> str:
    if not isinstance(value, str):
        return ""
    url = str(value).strip()
    return url if url.lower().startswith(("http://", "https://")) else ""


def redact_paths(value: object) -> str:
    """Redact machine-specific prefixes for display, leaving stored evidence intact."""
    text = _WORKSPACE_PATH.sub("<workspace>/", str(value))
    text = _PROJECT_PATH.sub("<project>/", text)
    return _USER_PATH.sub("<user>/", text)


def _restrict_markdown_links(state):
    for block in state.tokens:
        if not block.children:
            continue
        children = []
        links = []
        for token in block.children:
            if token.type == "link_open":
                href = safe_url(token.attrGet("href"))
                links.append(bool(href))
                if not href:
                    continue
                token.attrSet("href", href)
                token.attrSet("target", "_blank")
                token.attrSet("rel", "noopener noreferrer")
            elif token.type == "link_close" and not links.pop():
                continue
            children.append(token)
        block.children = children


# Accept link syntax before applying the destination policy so rejected links
# retain their formatted label without rendering either anchor or destination.
_MARKDOWN = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table").disable("image")
_MARKDOWN.validateLink = lambda _url: True
_MARKDOWN.core.ruler.after("inline", "http_links_only", _restrict_markdown_links)


def safe_markdown(value: object) -> Markup:
    return Markup(_MARKDOWN.render(str(value)))


def render_report_html(report: dict) -> str:
    env = Environment(
        loader=FileSystemLoader(PACKAGE_ROOT / "templates"),
        autoescape=select_autoescape(["html"]),
    )
    env.filters["safe_markdown"] = safe_markdown
    env.filters["safe_url"] = safe_url
    env.filters["redact_paths"] = redact_paths
    return env.get_template("report.html").render(report=report, **report)


def write_report(report: dict, output_dir: Path) -> dict[str, Path]:
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths = {name: output_dir / name for name in ("report.json", "report.html", "changes.patch", "trace.json")}
    for path in paths.values():
        if path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
            raise ValueError("Report artifacts must be ordinary unlinked files")
    paths["report.json"].write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    # Application and verification are independent: failed checks must not erase patches.
    # Legacy successful reports predate the explicit application flag.
    if report.get("schema_version") == "2.0":
        # Include every actual change, including agent-authored tests and edits
        # with no recorded finding; never derive an autonomous patch from claims.
        patch = "".join(change.get("patch", "") for change in report.get("changes", []))
    else:
        patch = "".join(
            f.get("remediation", {}).get("patch", "")
            for f in report["findings"]
            if f.get("remediation", {}).get("applied", f.get("status") in {"patched", "verified"}) is True
        )
    paths["changes.patch"].write_text(patch, encoding="utf-8")
    paths["trace.json"].write_text(json.dumps(report.get("timeline", []), ensure_ascii=False, indent=2), encoding="utf-8")
    # Evidence survives a presentation/template error.
    paths["report.html"].write_text(render_report_html(report), encoding="utf-8")
    for path in paths.values():
        path.chmod(0o600)
    return paths
