"""Serve the tools over HTTP, for AI apps that cannot start a program on this PC.

The server listens on this PC only. An HTTPS tunnel or reverse proxy in front
of it is what makes it reachable, and every request has to carry the access key.
"""
import hmac
import os
import sys

import uvicorn
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import PlainTextResponse

KEY_VARIABLE = "TEKLA_MCP_KEY"
MIN_KEY_LENGTH = 32

# Arguments that name a saved Tekla setting. A path here would make this PC
# open a file the caller picked, so over HTTP only plain names are accepted.
SETTING_NAMES = ("attributes", "attributes_file", "filter_name")


def check_remote_arguments(arguments: dict) -> None:
    """Refuse arguments that would let a remote caller choose a file to open."""
    if arguments.get("members_file"):
        raise ToolError("members_file is not available over HTTP. Pass members instead.")
    for key in SETTING_NAMES:
        value = arguments.get(key)
        # "attributes" is also a dictionary of values in set_elements_udas
        if isinstance(value, str) and ("/" in value or "\\" in value):
            raise ToolError(f"{key} must be the name of a saved setting, not a path.")


class RequireKey:
    """Turn away every request that does not carry the access key.

    The key can be sent as "X-API-Key: <key>" or "Authorization: Bearer <key>".
    """

    def __init__(self, app, key: str):
        self.app = app
        self.key = key.encode()

    def allows(self, headers) -> bool:
        for name, value in headers:
            if name == b"authorization":
                scheme, _, value = value.partition(b" ")
                if scheme.lower() != b"bearer":
                    continue
            elif name != b"x-api-key":
                continue
            # compare_digest takes the same time however much of the key is right
            if hmac.compare_digest(value, self.key):
                return True
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan" or (
                scope["type"] == "http" and self.allows(scope["headers"])):
            await self.app(scope, receive, send)
        elif scope["type"] == "http":
            response = PlainTextResponse("Missing or wrong access key.", status_code=401)
            await response(scope, receive, send)
        else:
            await send({"type": "websocket.close", "code": 1008})


def build_app(mcp, key: str, public_hosts=()):
    """Make the web app: the tools at /mcp, behind the access key.

    public_hosts are the names your tunnel or proxy is reached by. Requests
    naming any other host are refused, apart from this PC's own names.
    """
    if len(key) < MIN_KEY_LENGTH or not key.isascii():
        raise ValueError(
            f"Set {KEY_VARIABLE} to a random key of at least {MIN_KEY_LENGTH} characters.")

    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    for host in public_hosts:
        host = host.removeprefix("https://").rstrip("/")
        hosts += [host, f"{host}:*"]
        origins.append(f"https://{host}")

    mcp.remote = True
    app = mcp.streamable_http_app(
        # Each request stands alone and gets a plain JSON reply
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=hosts, allowed_origins=origins),
    )
    return RequireKey(app, key)


def serve(mcp, port: int, public_hosts=()) -> None:
    """Run the HTTP server until it is stopped."""
    try:
        app = build_app(mcp, os.environ.get(KEY_VARIABLE, "").strip(), public_hosts)
    except ValueError as error:
        sys.exit(f"{error}\nMake one with:\n"
                 '  uv run python -c "import secrets; print(secrets.token_urlsafe(32))"')
    uvicorn.run(app, host="127.0.0.1", port=port, ws="none")
