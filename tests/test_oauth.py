"""Sign-in for apps that cannot send the access key: register, type the key, get tokens."""
import base64
import hashlib
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

import remote
from tools import ServerWithTools

KEY = "k" * 40
SERVER = "https://tekla.example.com"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}


def start(key=KEY, redirect_hosts=()):
    app = remote.build_app(ServerWithTools("tekla", ""), key, ["tekla.example.com"], redirect_hosts)
    return TestClient(app, base_url=SERVER, follow_redirects=False)


@pytest.fixture
def client():
    with start() as client:
        yield client


def register(client, redirect=CALLBACK, method="none"):
    return client.post("/register", json={
        "redirect_uris": [redirect], "token_endpoint_auth_method": method,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"], "client_name": "<App>"})


def open_page(client, app):
    reply = client.get("/authorize", params={
        "response_type": "code", "client_id": app["client_id"], "redirect_uri": CALLBACK,
        "code_challenge": CHALLENGE, "code_challenge_method": "S256",
        "state": "xyz", "resource": f"{SERVER}/mcp"})
    assert reply.status_code == 302
    return client.get(reply.headers["location"])


def type_key(client, page, key):
    request = re.search(r'name=request value="([^"]+)"', page.text).group(1)
    return client.post("/consent", data={"request": request, "key": key})


def get_code(client, app):
    reply = type_key(client, open_page(client, app), KEY)
    assert reply.status_code == 302
    back = urlsplit(reply.headers["location"])
    assert f"{back.scheme}://{back.netloc}{back.path}" == CALLBACK
    query = parse_qs(back.query)
    assert query["state"] == ["xyz"]
    return query["code"][0]


def swap(client, app, **fields):
    data = {"client_id": app["client_id"], **fields}
    if app.get("client_secret"):
        data["client_secret"] = app["client_secret"]
    return client.post("/token", data=data)


def code_fields(code, verifier=VERIFIER):
    return {"grant_type": "authorization_code", "code": code,
            "redirect_uri": CALLBACK, "code_verifier": verifier}


def list_tools(client, token):
    return client.post("/mcp", json=LIST_TOOLS, headers={
        "Accept": "application/json, text/event-stream", "Authorization": f"Bearer {token}"})


def test_tells_an_app_where_to_sign_in(client):
    reply = client.post("/mcp", json=LIST_TOOLS)

    assert reply.status_code == 401
    address = re.search(r'resource_metadata="([^"]+)"', reply.headers["www-authenticate"]).group(1)
    resource = client.get(address).json()
    assert resource["resource"] == f"{SERVER}/mcp"

    server = resource["authorization_servers"][0].rstrip("/")
    metadata = client.get(f"{server}/.well-known/oauth-authorization-server").json()
    assert metadata["issuer"] == resource["authorization_servers"][0]
    assert metadata["registration_endpoint"] == f"{SERVER}/register"
    assert metadata["code_challenge_methods_supported"] == ["S256"]


@pytest.mark.parametrize("method", ["none", "client_secret_post"])
def test_an_app_signs_in_and_uses_the_tools(client, method):
    app = register(client, method=method).json()
    tokens = swap(client, app, **code_fields(get_code(client, app))).json()

    assert list_tools(client, tokens["access_token"]).status_code == 200

    again = swap(client, app, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
    assert list_tools(client, again.json()["access_token"]).status_code == 200


def test_sign_in_survives_a_restart_but_not_a_new_key():
    with start() as before:
        app = register(before).json()
        tokens = swap(before, app, **code_fields(get_code(before, app))).json()

    with start() as after:
        assert list_tools(after, tokens["access_token"]).status_code == 200
    with start(key="n" * 40) as new_key:
        assert list_tools(new_key, tokens["access_token"]).status_code == 401


def test_the_key_must_be_typed_to_get_a_code(client):
    page = open_page(client, register(client).json())

    assert "claude.ai" in page.text
    assert "&lt;App&gt;" in page.text and "<App>" not in page.text

    reply = type_key(client, page, "wrong" * 8)
    assert reply.status_code == 401
    assert "location" not in reply.headers


def test_refuses_a_code_used_twice_or_with_the_wrong_verifier(client):
    app = register(client).json()
    code = get_code(client, app)

    assert swap(client, app, **code_fields(code, "w" * 64)).status_code == 400
    assert swap(client, app, **code_fields(code)).status_code == 200
    assert swap(client, app, **code_fields(code)).status_code == 400


def test_a_refresh_token_does_not_open_the_tools(client):
    app = register(client).json()
    tokens = swap(client, app, **code_fields(get_code(client, app))).json()

    assert list_tools(client, tokens["refresh_token"]).status_code == 401
    assert list_tools(client, tokens["access_token"] + "x").status_code == 401
    assert list_tools(client, app["client_id"]).status_code == 401


@pytest.mark.parametrize("redirect, status", [
    (CALLBACK, 201),
    ("https://chatgpt.com/connector/oauth/abc", 201),
    ("http://localhost:3118/callback", 201),
    ("https://antigravity.google/oauth-callback", 201),
    ("https://evil.example.com/callback", 400),
    ("https://claude.ai.evil.example.com/callback", 400),
    ("http://claude.ai/api/mcp/auth_callback", 400),
])
def test_sends_sign_ins_only_to_known_sites(client, redirect, status):
    assert register(client, redirect).status_code == status


def test_another_site_can_be_allowed():
    with start(redirect_hosts=["apps.example.org"]) as client:
        assert register(client, "https://apps.example.org/callback").status_code == 201


def test_no_sign_in_without_a_public_name():
    app = remote.build_app(ServerWithTools("tekla", ""), KEY)
    with TestClient(app, base_url="http://localhost:8000") as client:
        assert client.post("/register", json={}).status_code == 401
        assert "www-authenticate" not in client.post("/mcp", json=LIST_TOOLS).headers
