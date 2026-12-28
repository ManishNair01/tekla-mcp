"""Sign-in (OAuth) for AI apps that cannot send the access key themselves.

The app registers itself, then opens a page on this server where you type the
access key. In return it gets tokens of its own, so it never sees the key.

Nothing is stored on disk. Registrations and tokens are signed with a secret
made from the access key, so they keep working when the server restarts and
all stop working when the key changes.
"""
import base64
import hashlib
import hmac
import html
import json
import secrets
import time
from urllib.parse import urlsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.routes import create_auth_routes, create_protected_resource_routes
from mcp.server.auth.settings import ClientRegistrationOptions
from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE, RequestBodyLimitMiddleware
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

# Where a signed-in app may be sent back to. A registration naming anywhere
# else is refused, so a stranger cannot have codes sent to their own site.
REDIRECT_HOSTS = ("claude.ai", "claude.com", "chatgpt.com", "antigravity.google")
THIS_PC = ("localhost", "127.0.0.1", "::1")

PAGE_SECONDS = 600                      # time to type the key
CODE_SECONDS = 300
ACCESS_SECONDS = 3600
REFRESH_SECONDS = 30 * 24 * 3600

PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
}


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class SignIn:
    """The OAuth provider and the web pages that go with it.

    issuer is the public address of this server, such as https://name.example.com.
    """

    def __init__(self, key: str, issuer: str, redirect_hosts=()):
        self.key = key.encode()
        self.secret = hmac.digest(self.key, b"tekla-mcp sign-in", hashlib.sha256)
        self.redirect_hosts = {*REDIRECT_HOSTS, *(h.lower() for h in redirect_hosts)}
        self.codes: dict[str, AuthorizationCode] = {}
        self.issuer = issuer
        self.resource_metadata_url = f"{issuer}/.well-known/oauth-protected-resource/mcp"

        routes = [
            *create_auth_routes(
                self, AnyHttpUrl(issuer),
                client_registration_options=ClientRegistrationOptions(enabled=True)),
            *create_protected_resource_routes(AnyHttpUrl(f"{issuer}/mcp"), [AnyHttpUrl(issuer)]),
            Route("/consent", self.consent, methods=["GET", "POST"]),
        ]
        self.paths = {route.path for route in routes}
        self.web = RequestBodyLimitMiddleware(Starlette(routes=routes), DEFAULT_MAX_REQUEST_BODY_SIZE)

    # -- signed values -------------------------------------------------------

    def sign(self, kind: str, data: dict, seconds: int | None = None) -> str:
        data = {**data, "kind": kind, "nonce": secrets.token_urlsafe(8)}
        if seconds:
            data["expires"] = int(time.time()) + seconds
        body = _encode(json.dumps(data, separators=(",", ":")).encode())
        return f"{body}.{self._signature(body)}"

    def unsign(self, kind: str, value: str) -> dict | None:
        """Return what was signed, or None if it was altered, expired or of another kind."""
        body, _, signature = value.partition(".")
        if not hmac.compare_digest(signature.encode(), self._signature(body).encode()):
            return None
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if data["kind"] != kind or data.get("expires", time.time() + 1) < time.time():
            return None
        return data

    def _signature(self, body: str) -> str:
        return _encode(hmac.digest(self.secret, body.encode(), hashlib.sha256))

    # -- registration --------------------------------------------------------

    def allows_redirect(self, uri: str) -> bool:
        parts = urlsplit(uri)
        if parts.hostname in THIS_PC:
            return True
        return parts.scheme == "https" and parts.hostname in self.redirect_hosts

    async def register_client(self, client: OAuthClientInformationFull) -> None:
        for uri in client.redirect_uris or []:
            if not self.allows_redirect(str(uri)):
                print(f"Refused to register an app that returns to {uri}. If you trust it, "
                      f"restart with --allow-redirect {urlsplit(str(uri)).hostname}")
                raise RegistrationError(
                    "invalid_redirect_uri", f"This server does not send sign-ins to {uri}")
        record = client.model_dump(mode="json", include={
            "redirect_uris", "token_endpoint_auth_method", "grant_types", "scope", "client_name"})
        # The registration travels inside the id, so there is nothing to store.
        # The SDK replies with this same object, so the app gets these values.
        client.client_id = self.sign("client", record)
        if client.client_secret:
            client.client_secret = self._signature("secret:" + client.client_id)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        record = self.unsign("client", client_id)
        if record is None:
            return None
        del record["kind"], record["nonce"]
        secret = None
        if record["token_endpoint_auth_method"] != "none":
            secret = self._signature("secret:" + client_id)
        return OAuthClientInformationFull(client_id=client_id, client_secret=secret, **record)

    # -- the page where the key is typed -------------------------------------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        request = self.sign("request", {
            "client_id": client.client_id,
            "client_name": client.client_name,
            "params": params.model_dump(mode="json"),
        }, PAGE_SECONDS)
        return construct_redirect_uri(f"{self.issuer}/consent", request=request)

    async def consent(self, request: Request):
        posted = request.method == "POST"
        fields = await request.form() if posted else request.query_params
        token = str(fields.get("request", ""))
        asked = self.unsign("request", token)
        if asked is None:
            return self.page("<p>This sign-in link has expired. Start again from your AI app.</p>", 400)

        params = AuthorizationParams(**asked["params"])
        wrong = posted and not hmac.compare_digest(str(fields.get("key", "")).strip().encode(), self.key)
        if posted and not wrong:
            return self.allow(asked["client_id"], params)

        name = html.escape(asked["client_name"] or "An app")
        host = html.escape(urlsplit(str(params.redirect_uri)).hostname or "")
        return self.page(
            f"<p><b>{name}</b> wants to read and change the model open in Tekla Structures "
            f"on this PC. After you allow it, you are sent back to <b>{host}</b>.</p>"
            "<p>Enter the access key only if you started this yourself.</p>"
            + ("<p role=alert>That key is not right.</p>" if wrong else "") +
            "<form method=post action=/consent>"
            f'<input type=hidden name=request value="{html.escape(token)}">'
            "<label>Access key <input type=password name=key required autofocus></label> "
            "<button>Allow</button></form>",
            401 if wrong else 200)

    def page(self, body: str, status: int = 200) -> HTMLResponse:
        return HTMLResponse(
            "<!doctype html><html lang=en><meta charset=utf-8>"
            '<meta name=viewport content="width=device-width,initial-scale=1">'
            "<title>Allow access to Tekla</title>"
            "<style>body{font:16px system-ui;max-width:32rem;margin:3rem auto;padding:0 1rem}"
            "input,button{font:inherit;padding:.3rem}</style>"
            f"<h1>Allow access to Tekla</h1>{body}",
            status_code=status, headers=PAGE_HEADERS)

    def allow(self, client_id: str, params: AuthorizationParams) -> RedirectResponse:
        now = time.time()
        self.codes = {code: item for code, item in self.codes.items() if item.expires_at > now}
        code = secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code,
            client_id=client_id,
            scopes=params.scopes or [],
            expires_at=now + CODE_SECONDS,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
        )
        url = construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)
        return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})

    # -- tokens --------------------------------------------------------------

    def issue(self, client_id: str, scopes: list[str]) -> OAuthToken:
        data = {"client_id": client_id, "scopes": scopes}
        return OAuthToken(
            access_token=self.sign("access", data, ACCESS_SECONDS),
            refresh_token=self.sign("refresh", data, REFRESH_SECONDS),
            expires_in=ACCESS_SECONDS,
            scope=" ".join(scopes) or None,
        )

    async def load_authorization_code(self, client, code: str) -> AuthorizationCode | None:
        return self.codes.get(code)

    async def exchange_authorization_code(self, client, code: AuthorizationCode) -> OAuthToken:
        if self.codes.pop(code.code, None) is None:
            raise TokenError("invalid_grant", "authorization code was already used")
        return self.issue(client.client_id, code.scopes)

    async def load_refresh_token(self, client, token: str) -> RefreshToken | None:
        data = self.unsign("refresh", token)
        if data is None:
            return None
        return RefreshToken(token=token, client_id=data["client_id"],
                            scopes=data["scopes"], expires_at=data["expires"])

    async def exchange_refresh_token(self, client, token: RefreshToken, scopes: list[str]) -> OAuthToken:
        return self.issue(client.client_id, scopes)

    async def load_access_token(self, token: str) -> AccessToken | None:
        data = self.unsign("access", token)
        if data is None:
            return None
        return AccessToken(token=token, client_id=data["client_id"],
                           scopes=data["scopes"], expires_at=data["expires"])

    def accepts(self, token: str) -> bool:
        return self.unsign("access", token) is not None
