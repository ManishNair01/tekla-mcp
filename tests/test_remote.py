"""The HTTP mode: who gets in, and what a remote caller may ask for."""
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from starlette.testclient import TestClient

import remote
from tools import TOOLS, ServerWithTools

KEY = "k" * 40
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}


@pytest.fixture
def client():
    app = remote.build_app(ServerWithTools("tekla", ""), KEY, ["tekla.example.com"])
    with TestClient(app, base_url="http://localhost:8000") as client:
        yield client


def ask(client, **headers):
    headers = {"Accept": "application/json, text/event-stream", **headers}
    return client.post("/mcp", json=LIST_TOOLS, headers=headers)


@pytest.mark.parametrize("headers", [
    {},
    {"X-API-Key": "wrong" * 8},
    {"X-API-Key": KEY[:-1]},
    {"Authorization": KEY},
    {"Authorization": "Basic " + KEY},
])
def test_refuses_a_request_without_the_key(client, headers):
    assert ask(client, **headers).status_code == 401


@pytest.mark.parametrize("headers", [
    {"X-API-Key": KEY},
    {"Authorization": "Bearer " + KEY},
])
def test_lists_the_tools_to_a_caller_with_the_key(client, headers):
    reply = ask(client, **headers)

    assert reply.status_code == 200
    names = {tool["name"] for tool in reply.json()["result"]["tools"]}
    assert {tool.name for tool in TOOLS} <= names


@pytest.mark.parametrize("host, status", [
    ("tekla.example.com", 200),
    ("someone-else.example.com", 421),
])
def test_answers_only_to_known_host_names(client, host, status):
    assert ask(client, Host=host, **{"X-API-Key": KEY}).status_code == status


@pytest.mark.parametrize("key", ["", "short", "é" * 40])
def test_needs_a_long_key_to_start(key):
    with pytest.raises(ValueError, match="TEKLA_MCP_KEY"):
        remote.build_app(ServerWithTools("tekla", ""), key)


@pytest.mark.parametrize("arguments", [
    {"members_file": r"C:\Users\someone\members.json"},
    {"attributes_file": r"\\other-pc\share\setting"},
    {"attributes": "../setting"},
    {"filter_name": r"folder\filter"},
    {"nc_settings": r"folder\custom"},
    {"symbol_file": r"\\other-pc\share\xsteel"},
    {"symbol_file": "../xsteel"},
    {"path": r"C:\models\arch.ifc"},
])
def test_refuses_to_open_files_a_remote_caller_picks(arguments):
    with pytest.raises(ToolError):
        remote.check_remote_arguments(arguments)


def test_allows_setting_names_and_attribute_values():
    remote.check_remote_arguments({"attributes_file": "standard"})
    remote.check_remote_arguments({"symbol_file": "xsteel"})
    remote.check_remote_arguments({"attributes": {"comment": "a/b"}})


def test_checks_arguments_on_a_call_over_http(client):
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
        "name": "create_steel_members", "arguments": {"members_file": "x.json"}}}

    reply = client.post("/mcp", json=call, headers={
        "Accept": "application/json, text/event-stream", "X-API-Key": KEY})

    result = reply.json()["result"]
    assert result["isError"]
    assert "not available over HTTP" in result["content"][0]["text"]
