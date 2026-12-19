from clauseguard.standards import import_document

def test_sections_preserve_hierarchy_ignore_code_and_keep_saved_versions():
    text = chr(10).join(["# Version policy", "## Normalization", "Normalize versions.",
        "```text", "1.0 is a value, not a clause", "# literal heading", "```",
        "## Ordering", "Compare numeric segments."])
    document = import_document({"title":"Policy", "version":"1", "text":text})
    assert [r["title"] for r in document["requirements"]] == ["Version policy / Normalization", "Version policy / Ordering"]
    assert document["requirements"][0]["line_start"] == 2
    assert "# literal heading" in document["requirements"][0]["text"]
    assert import_document(document) == document
    legacy = import_document({"title":"Policy", "version":"1", "text":text, "parser_version":1})
    assert "parser_version" not in legacy and import_document(legacy) == legacy
    assert len(legacy["requirements"]) > len(document["requirements"])
    adjacent = import_document({"title":"Policy", "version":"1",
        "text":chr(10).join(["# First", "Do first.", "# Second", "## Child", "Do second."])})
    assert adjacent["requirements"][0]["text"] == "# First" + chr(10) + "Do first."
    assert adjacent["requirements"][1]["title"] == "Second / Child"
    text = chr(10).join(["", "Contract", "========", "Follow these steps:", "1. first step", "2. second step", "", "    # code heading", "    3. code item"])
    markdown = import_document({"title":"Policy", "version":"1", "text":text})
    assert markdown["text"] == text and len(markdown["requirements"]) == 1
    assert markdown["requirements"][0]["line_start"] == 2
    numbered = import_document({"title":"Policy", "version":"1", "text":"1. Require A" + chr(10) + "2. Require B"})
    assert len(numbered["requirements"]) == 2
    assert import_document(markdown) == markdown
    rfc = import_document({"title":"RFC", "version":"1", "text":chr(10).join(["4.1. Add", "Add a value.", "", "4.2. Remove", "Remove a value."])})
    assert len(rfc["requirements"]) == 2
    version_body = import_document({"title":"Policy", "version":"1", "text":"Supported releases:" + chr(10) + "1.0 remains supported." + chr(10) + "Keep the behavior."})
    assert len(version_body["requirements"]) == 1
