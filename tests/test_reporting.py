import json
from pathlib import PurePosixPath

import pytest

from clauseguard import reporting


PROJECT = PurePosixPath("/", "Volumes", "SSD", "projects", "clauseguard")


@pytest.mark.parametrize(("value", "expected"), [
    ("  HTTP://example.test/a  ", "HTTP://example.test/a"),
    ("https://example.test/a?q=b", "https://example.test/a?q=b"),
    ("javascript:alert(1)", ""),
    ("//example.test/a", ""),
    ("file:///tmp/test.html", ""),
    (None, ""),
    (b"https://example.test", ""),
])
def test_safe_url(value, expected):
    assert reporting.safe_url(value) == expected


@pytest.mark.parametrize(("source", "label"), [
    ("[archive](ftp://example.org/spec)", "archive"),
    ("[local](relative-notes.txt)", "local"),
    ("[script](javascript:alert(1))", "script"),
    ("[file](file:///tmp/test.html)", "file"),
])
def test_safe_markdown_disallowed_destinations_are_plain_text(source, label):
    assert reporting.safe_markdown(source) == f"<p>{label}</p>\n"


def test_safe_markdown_keeps_https_links_without_active_html_or_images():
    rendered = reporting.safe_markdown(
        "[RFC](https://www.rfc-editor.org/rfc/rfc6901)\n\n"
        '<script>alert(1)</script>\n\n![external](https://example.org/image.png)\n\n'
        "https://example.org/plain"
    )
    assert ('<a href="https://www.rfc-editor.org/rfc/rfc6901" target="_blank" '
            'rel="noopener noreferrer">RFC</a>') in rendered
    assert "<script>" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "<img" not in rendered
    assert "<p>https://example.org/plain</p>" in rendered


def test_redact_paths_preserves_traceback_context_and_other_paths():
    text = (f'  File "{PROJECT / "outputs/run-1/workspace/src/check.py"}", line 42\n'
            f"Project file: '{PROJECT / 'repo/README.md'}'\n"
            "Python: /Users/alice/.local/bin/python; input: /tmp/input.py")
    assert reporting.redact_paths(text) == (
        '  File "<workspace>/src/check.py", line 42\n'
        "Project file: '<project>/repo/README.md'\n"
        "Python: <user>/.local/bin/python; input: /tmp/input.py"
    )


def test_redact_paths_handles_other_volumes_and_users():
    assert reporting.redact_paths(
        "/Users/example/task-local/build-output "
        "/Volumes/Example/sample/run/workspace/test.py "
        "/Volumes/Example/sample/repo/src/example.py "
        "/etc/hosts /usr/bin/python jsonpointer.py"
    ) == (
        "<user>/task-local/build-output <workspace>/test.py <project>/src/example.py "
        "/etc/hosts /usr/bin/python jsonpointer.py"
    )


def test_render_report_links_imported_clause_and_preserves_evidence_labels():
    report = {
        "schema_version": "2.0",
        "standard": {
            "name": "/Users/example/private/standard.md",
            "version": "/Volumes/Example/sample/repo/versions/v2",
            "requirements": None,
            "review_requirements": [{"id": "DOC-002", "title": "Array indices"}],
        },
        "findings": [{
            "id": "CG-001",
            "requirement_id": "DOC-002",
            "title": "Reject leading zeros",
            "file": "jsonpointer.py",
            "evidence": {"source_sha256": "abc123"},
            "remediation": {"disposition": {
                "status": "retained",
                "reason": "See /Users/example/task-local/build-output",
                "current": True,
            }},
        }],
        "commands": [{"id": "cmd-92f2", "arguments": ["-m", "unittest"]},
                     {"arguments": ["-V"]}],
        "verification": {"status": "not_run", "boundary": "/Volumes/Example/sample/run/workspace/test.py"},
    }
    html = reporting.render_report_html(report)
    assert 'id="requirement-DOC-002"' in html and 'href="#requirement-DOC-002"' in html
    assert '<span class="cmd-id">cmd-92f2</span>' in html
    assert '<span class="cmd-id">cmd-2</span>' in html
    assert "基线文件 SHA-256：abc123" in html
    assert "修复角色处置记录：保留</strong> · See &lt;user&gt;/task-local/build-output" in html
    assert "&lt;workspace&gt;/test.py" in html
    assert "&lt;user&gt;/private/standard.md &lt;project&gt;/versions/v2" in html
    assert "/Users/example/" not in html and "/Volumes/Example/" not in html


def test_report_display_filters_leave_evidence_unmodified(tmp_path, monkeypatch):
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "report.html").write_text(
        '<a href="{{ url | safe_url }}">source</a>'
        '<pre>{{ timeline[0].stderr | redact_paths }}</pre>',
        encoding="utf-8",
    )
    monkeypatch.setattr(reporting, "PACKAGE_ROOT", tmp_path)
    report = {
        "schema_version": "2.0",
        "url": "javascript:alert(1)",
        "timeline": [{"stderr": f"File {PROJECT / 'outputs/run-1/workspace/check.py'} <script>"}],
        "collaboration": {"review": {"evidence_id": "saved-approval"}},
    }
    paths = reporting.write_report(report, tmp_path / "export")

    assert paths["report.html"].read_text() == (
        '<a href="">source</a><pre>File &lt;workspace&gt;/check.py &lt;script&gt;</pre>'
    )
    assert json.loads(paths["report.json"].read_text()) == report
    assert json.loads(paths["trace.json"].read_text()) == report["timeline"]
