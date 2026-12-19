from clauseguard.collaboration import Collaboration

def test_large_replacement_and_unicode_line_reads(workspace):
    before = ("字" * 136000 + "MARKER" + chr(10) + "last").encode()
    path = workspace.workspace / "large.js"
    path.write_bytes(before); workspace._baseline["large.js"] = before
    result = workspace.replace_text("large.js", "MARKER", "changed")
    assert path.read_bytes() == before.replace(b"MARKER", b"changed")
    assert result["patch_truncated"]
    for tool, expected in (("read_file", path.read_text()), ("read_baseline", before.decode())):
        team = Collaboration(workspace); team.begin("reviewer", 1)
        offset, column = 1, 0; chunks = {}
        while True:
            page = team.invoke("reviewer", tool, {"path":"large.js", "offset":offset, "column":column})
            assert len(page["content"].encode()) < 32 * 1024
            for row in page["lines"]: chunks.setdefault(row["line"], []).append(row["text"])
            if page["file_complete"]: break
            following = (page["next_offset"], page["next_column"])
            assert following > (offset, column)
            offset, column = following
        assert ["".join(chunks[n]) for n in sorted(chunks)] == expected.splitlines()

def test_reading_evidence_does_not_rewrite_deliverables(workspace):
    workspace.save_report(workspace.build_report())
    paths = [workspace.output_dir / name for name in ("report.json", "changes.patch")]
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths]
    team = Collaboration(workspace); team.begin("inspector", 1)
    for _ in range(2): team.invoke("inspector", "read_evidence", {"section":"audit"})
    assert [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths] == before
