"""Serve the tools over HTTP, for AI apps that cannot start a program on this PC.

The server listens on this PC only. An HTTPS tunnel or reverse proxy in front
of it is what makes it reachable, and every request has to carry the access key,
or a token from signing in with that key (see oauth.py).
"""
import hmac
import os
import sys

import uvicorn
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import PlainTextResponse

from oauth import SignIn

KEY_VARIABLE = "TEKLA_MCP_KEY"
MIN_KEY_LENGTH = 32

# Arguments that name a saved Tekla setting. A path here would make this PC
# open a file the caller picked, so over HTTP only plain names are accepted.
SETTING_NAMES = ("attributes", "attributes_file", "filter_name", "nc_settings", "symbol_file")


def check_remote_arguments(arguments: dict) -> None:
    """Refuse arguments that would let a remote caller choose a file to open."""
    if arguments.get("members_file"):
        raise ToolError("members_file is not available over HTTP. Pass members instead.")
    for key in ("path", "marks_file", "output_file"):
        if arguments.get(key):
            raise ToolError(f"{key} is not available over HTTP: it names a file on this PC.")
    for key in SETTING_NAMES:
        value = arguments.get(key)
        # "attributes" is also a dictionary of values in set_elements_udas
        if isinstance(value, str) and ("/" in value or "\\" in value):
            raise ToolError(f"{key} must be the name of a saved setting, not a path.")


class RequireKey:
    """Turn away every request that does not carry the access key.

    The key can be sent as "X-API-Key: <key>" or "Authorization: Bearer <key>".
    With sign_in, its pages are open to anyone and its tokens are accepted too.
    """

    def __init__(self, app, key: str, sign_in: SignIn | None = None):
        self.app = app
        self.key = key.encode()
        self.sign_in = sign_in

    def allows(self, headers) -> bool:
        for name, value in headers:
            if name == b"authorization":
                scheme, _, value = value.partition(b" ")
                if scheme.lower() != b"bearer":
                    continue
                if self.sign_in and self.sign_in.accepts(value.decode("latin-1")):
                    return True
            elif name != b"x-api-key":
                continue
            # compare_digest takes the same time however much of the key is right
            if hmac.compare_digest(value, self.key):
                return True
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
        elif scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
        elif self.sign_in and scope["path"] in self.sign_in.paths:
            await self.sign_in.web(scope, receive, send)
        elif self.allows(scope["headers"]):
            await self.app(scope, receive, send)
        else:
            headers = {}
            if self.sign_in:
                # Tells an app where to start signing in
                headers["WWW-Authenticate"] = (
                    f'Bearer resource_metadata="{self.sign_in.resource_metadata_url}"')
            response = PlainTextResponse(
                "Missing or wrong access key.", status_code=401, headers=headers)
            await response(scope, receive, send)


def build_app(mcp, key: str, public_hosts=(), redirect_hosts=()):
    """Make the web app: the tools at /mcp, behind the access key.

    public_hosts are the names your tunnel or proxy is reached by. Requests
    naming any other host are refused, apart from this PC's own names. Apps
    sign in at the first of them. redirect_hosts adds to the sites a signed-in
    app may be sent back to.
    """
    if len(key) < MIN_KEY_LENGTH or not key.isascii():
        raise ValueError(
            f"Set {KEY_VARIABLE} to a random key of at least {MIN_KEY_LENGTH} characters.")

    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    public_hosts = [host.removeprefix("https://").rstrip("/") for host in public_hosts]
    for host in public_hosts:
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
    sign_in = None
    if public_hosts:
        sign_in = SignIn(key, f"https://{public_hosts[0]}", redirect_hosts)
    return RequireKey(app, key, sign_in)


def serve(mcp, port: int, public_hosts=(), redirect_hosts=()) -> None:
    """Run the HTTP server until it is stopped."""
    try:
        key = os.environ.get(KEY_VARIABLE, "").strip()
        app = build_app(mcp, key, public_hosts, redirect_hosts)
    except ValueError as error:
        sys.exit(f"{error}\nMake one with:\n"
                 '  uv run python -c "import secrets; print(secrets.token_urlsafe(32))"')
    uvicorn.run(app, host="127.0.0.1", port=port, ws="none")
