from __future__ import annotations

import asyncio

from server import create_mcp
from tools.widget_probe import WIDGET_URI


def test_widget_probe_tool_and_resource_metadata():
    server = create_mcp()
    tools = asyncio.run(server.list_tools())
    probe = next(t for t in tools if t.name == "artifact_file_probe")
    assert probe.meta["ui"]["resourceUri"] == WIDGET_URI
    assert probe.meta["ui"]["visibility"] == ["model", "app"]
    assert probe.meta["openai/outputTemplate"] == WIDGET_URI
    assert probe.meta["openai/widgetAccessible"] is True
    resources = asyncio.run(server.list_resources())
    resource = next(r for r in resources if str(r.uri) == WIDGET_URI)
    assert resource.mime_type == "text/html;profile=mcp-app"


def test_widget_probe_html_contains_save_handoff():
    server = create_mcp()
    result = asyncio.run(server.read_resource(WIDGET_URI))
    text = str(result)
    for token in (
        "ui/initialize",
        "ui/notifications/initialized",
        "ui/notifications/tool-input",
        "tools/call",
        "openai:set_globals",
        "getFileDownloadUrl",
        "save_chatgpt_download_url",
        "record_artifact_probe",
        "probe:",
        "script loaded",
        "toolInput",
        "targetFor",
        "WallerPapper",
        "result",
    ):
        assert token in text


def test_probe_input_is_plain_string_not_file_param():
    server = create_mcp()
    tools = asyncio.run(server.list_tools())
    probe = next(t for t in tools if t.name == "artifact_file_probe")
    assert probe.input_schema["properties"]["artifact_id"]["type"] == "string"
    assert not probe.meta.get("openai/fileParams")


def test_widget_download_save_tool_is_app_only_string_contract():
    server = create_mcp()
    tools = asyncio.run(server.list_tools())
    save_tool = next(t for t in tools if t.name == "save_chatgpt_download_url")
    assert save_tool.meta["ui"]["visibility"] == ["app"]
    assert save_tool.input_schema["properties"]["download_url"]["type"] == "string"
    assert save_tool.input_schema["properties"]["target"]["type"] == "string"
    assert not save_tool.meta.get("openai/fileParams")


def test_server_advertises_mcp_apps_extension():
    server = create_mcp()
    capabilities = server._lowlevel_server.get_capabilities()
    assert capabilities.extensions is not None
    assert "io.modelcontextprotocol/ui" in capabilities.extensions
