from __future__ import annotations

import asyncio

from server import create_mcp
from tools.widget_probe import WIDGET_URI


def test_widget_probe_tool_and_resource_metadata():
    server = create_mcp()
    tools = asyncio.run(server.list_tools())
    probe = next(t for t in tools if t.name == "artifact_file_probe")
    assert probe.meta["ui"]["resourceUri"] == WIDGET_URI
    assert probe.meta["openai/outputTemplate"] == WIDGET_URI
    assert probe.meta["openai/widgetAccessible"] is True
    resources = asyncio.run(server.list_resources())
    resource = next(r for r in resources if str(r.uri) == WIDGET_URI)
    assert resource.mime_type == "text/html+skybridge"


def test_widget_probe_html_contains_staged_diagnostics():
    server = create_mcp()
    result = asyncio.run(server.read_resource(WIDGET_URI))
    text = str(result)
    for token in ("openai:set_globals", "getFileDownloadUrl", "record_artifact_probe", "probe:", "script loaded", "toolInput"):
        assert token in text


def test_probe_input_is_plain_string_not_file_param():
    server = create_mcp()
    tools = asyncio.run(server.list_tools())
    probe = next(t for t in tools if t.name == "artifact_file_probe")
    assert probe.input_schema["properties"]["artifact_id"]["type"] == "string"
    assert not probe.meta.get("openai/fileParams")
