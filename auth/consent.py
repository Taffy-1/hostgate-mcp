from __future__ import annotations

import asyncio
import html
import time
import logging

from mcp.server.auth.provider import (
    AuthorizeError,
)
from collections import defaultdict, deque
from urllib.parse import parse_qs

from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    RedirectResponse,
    Response,
)

from mcp.server.mcpserver import MCPServer

from .passwords import (
    validate_owner_password_hash,
    verify_owner_password,
)
from .provider import LocalOAuthProvider
from urllib.parse import urlparse


MAX_FORM_BYTES = 8 * 1024

LOGIN_WINDOW_SECONDS = 300
MAX_LOGIN_FAILURES = 5




BASE_SECURITY_HEADERS = {
    "Cache-Control":
        "no-store, no-cache, must-revalidate",
    "Pragma":
        "no-cache",
    "Referrer-Policy":
        "no-referrer",
    "X-Content-Type-Options":
        "nosniff",
    "X-Frame-Options":
        "DENY",
}


def _redirect_origin(
    redirect_uri: str,
) -> str:
    """
    Return the origin of an already validated OAuth
    redirect URI.

    Examples:

        https://chatgpt.com/connector/oauth/abc
        -> https://chatgpt.com

        http://localhost:6274/oauth/callback/debug
        -> http://localhost:6274
    """

    parsed = urlparse(
        redirect_uri
    )

    if not parsed.scheme:
        raise ValueError(
            "Redirect URI has no scheme."
        )

    if not parsed.hostname:
        raise ValueError(
            "Redirect URI has no hostname."
        )

    host = parsed.hostname

    # IPv6 origins require brackets.
    if ":" in host:
        host = f"[{host}]"

    if parsed.port is not None:
        return (
            f"{parsed.scheme}://"
            f"{host}:"
            f"{parsed.port}"
        )

    return (
        f"{parsed.scheme}://"
        f"{host}"
    )


def _security_headers(
    *,
    redirect_uri: str | None = None,
) -> dict[str, str]:

    headers = dict(
        BASE_SECURITY_HEADERS
    )

    if redirect_uri is None:

        form_action = "'self'"

    else:

        origin = _redirect_origin(
            redirect_uri
        )

        form_action = (
            f"'self' {origin}"
        )

    headers[
        "Content-Security-Policy"
    ] = (
        "default-src 'none'; "
        "style-src 'unsafe-inline'; "
        f"form-action {form_action}; "
        "frame-ancestors 'none'; "
        "base-uri 'none'"
    )

    return headers

logger = logging.getLogger(__name__)

class LoginRateLimiter:

    def __init__(self) -> None:

        self._failures: dict[
            str,
            deque[float],
        ] = defaultdict(deque)

        self._lock = asyncio.Lock()

    async def allowed(
        self,
        key: str,
    ) -> bool:

        now = time.monotonic()

        async with self._lock:

            failures = self._failures[
                key
            ]

            self._prune(
                failures,
                now,
            )

            return (
                len(failures)
                <
                MAX_LOGIN_FAILURES
            )

    async def record_failure(
        self,
        key: str,
    ) -> None:

        now = time.monotonic()

        async with self._lock:

            failures = self._failures[
                key
            ]

            self._prune(
                failures,
                now,
            )

            failures.append(
                now
            )

    async def record_success(
        self,
        key: str,
    ) -> None:

        async with self._lock:

            self._failures.pop(
                key,
                None,
            )

    @staticmethod
    def _prune(
        failures: deque[float],
        now: float,
    ) -> None:

        cutoff = (
            now
            - LOGIN_WINDOW_SECONDS
        )

        while (
            failures
            and failures[0] < cutoff
        ):
            failures.popleft()


def _client_key(
    request: Request,
) -> str:

    cloudflare_ip = request.headers.get(
        "cf-connecting-ip"
    )

    if cloudflare_ip:
        return cloudflare_ip

    if request.client:
        return request.client.host

    return "unknown"


def _response(
    content: str,
    *,
    status_code: int = 200,
    redirect_uri: str | None = None,
) -> HTMLResponse:

    return HTMLResponse(
        content,
        status_code=status_code,
        headers=_security_headers(
            redirect_uri=redirect_uri
        ),
    )


def _error_page(
    message: str,
    *,
    status_code: int = 400,
) -> HTMLResponse:

    safe_message = html.escape(
        message
    )

    return _response(
        f"""
<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <title>Local File MCP</title>
</head>
<body>
    <h2>Authorization failed</h2>
    <p>{safe_message}</p>
</body>
</html>
""",
        status_code=status_code,
    )


async def _read_form(
    request: Request,
) -> dict[str, str]:

    body = await request.body()

    if len(body) > MAX_FORM_BYTES:
        raise ValueError(
            "Form body is too large."
        )

    content_type = request.headers.get(
        "content-type",
        "",
    )

    if not content_type.startswith(
        "application/x-www-form-urlencoded"
    ):
        raise ValueError(
            "Unsupported content type."
        )

    try:
        text = body.decode(
            "utf-8"
        )

    except UnicodeDecodeError as exc:
        raise ValueError(
            "Invalid form encoding."
        ) from exc

    parsed = parse_qs(
        text,
        keep_blank_values=True,
        strict_parsing=False,
    )

    return {
        key: values[-1]
        for key, values
        in parsed.items()
        if values
    }


def register_consent_routes(
    mcp: MCPServer,
    *,
    provider: LocalOAuthProvider,
    owner_password_hash: str,
) -> None:

    # Fail closed during startup.
    validate_owner_password_hash(
        owner_password_hash
    )

    limiter = LoginRateLimiter()

    @mcp.custom_route(
        "/oauth/consent",
        methods=["GET"],
    )
    async def consent_get(
        request: Request,
    ) -> Response:

        request_id = (
            request
            .query_params
            .get("request_id")
        )

        if (
            not request_id
            or len(request_id) > 256
        ):
            return _error_page(
                "Invalid authorization request."
            )

        pending = await (
            provider.storage
            .get_pending_authorization(
                request_id
            )
        )

        if pending is None:
            return _error_page(
                "Authorization request is invalid "
                "or expired."
            )

        client = await provider.get_client(
            pending.client_id
        )

        if client is None:
            return _error_page(
                "OAuth client no longer exists."
            )

        client_name = (
            getattr(
                client,
                "client_name",
                None,
            )
            or pending.client_id
        )

        safe_client_name = html.escape(
            str(client_name)
        )

        safe_client_id = html.escape(
            pending.client_id
        )

        safe_resource = html.escape(
            pending.resource or ""
        )

        safe_request_id = html.escape(
            request_id,
            quote=True,
        )

        scope_items = "".join(
            "<li>"
            + html.escape(scope)
            + "</li>"
            for scope
            in pending.scopes
        )

        return _response(
            f"""
<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta
        name="viewport"
        content="width=device-width, initial-scale=1"
    >
    <title>Authorize Local File MCP</title>

    <style>
        body {{
            font-family: system-ui, sans-serif;
            max-width: 680px;
            margin: 60px auto;
            padding: 0 24px;
            line-height: 1.5;
        }}

        .box {{
            border: 1px solid #ccc;
            border-radius: 10px;
            padding: 24px;
        }}

        input[type=password] {{
            box-sizing: border-box;
            width: 100%;
            padding: 10px;
            margin-top: 8px;
        }}

        .actions {{
            margin-top: 24px;
            display: flex;
            gap: 12px;
        }}

        button {{
            padding: 10px 18px;
        }}

        code {{
            overflow-wrap: anywhere;
        }}
    </style>
</head>

<body>

<div class="box">

<h2>Local File MCP authorization</h2>

<p>
    <strong>Client:</strong>
    {safe_client_name}
</p>

<p>
    <strong>Client ID:</strong>
    <code>{safe_client_id}</code>
</p>

<p>
    <strong>Requested resource:</strong>
    <code>{safe_resource}</code>
</p>

<p>
    <strong>Requested permissions:</strong>
</p>

<ul>
    {scope_items}
</ul>

<form method="post" action="/oauth/consent">

    <input
        type="hidden"
        name="request_id"
        value="{safe_request_id}"
    >

    <label>
        Owner password
        <input
            type="password"
            name="password"
            autocomplete="current-password"
            required
        >
    </label>

    <div class="actions">

        <button
            type="submit"
            name="action"
            value="allow"
        >
            Allow
        </button>

        <button
            type="submit"
            name="action"
            value="deny"
            formnovalidate
        >
            Deny
        </button>

    </div>

</form>

</div>

</body>
</html>
""",
redirect_uri=(
    pending.redirect_uri
)

        )

    @mcp.custom_route(
        "/oauth/consent",
        methods=["POST"],
    )
    async def consent_post(
        request: Request,
    ) -> Response:

        try:
            form = await _read_form(
                request
            )

        except ValueError:
            return _error_page(
                "Invalid authorization request."
            )

        request_id = form.get(
            "request_id",
            "",
        )

        action = form.get(
            "action",
            "",
        )

        if (
            not request_id
            or len(request_id) > 256
        ):
            return _error_page(
                "Invalid authorization request."
            )

        if action == "deny":

            try:
                redirect_url = await (
                    provider
                    .deny_authorization(
                        request_id
                    )
                )

            except Exception:
                return _error_page(
                    "Authorization request is invalid "
                    "or expired."
                )

            return RedirectResponse(
                redirect_url,
                status_code=303,
                headers=BASE_SECURITY_HEADERS
            )

        if action != "allow":
            return _error_page(
                "Invalid authorization action."
            )

        key = _client_key(
            request
        )

        if not await limiter.allowed(
            key
        ):
            return _error_page(
                "Too many failed authentication "
                "attempts. Try again later.",
                status_code=429,
            )

        password = form.get(
            "password",
            "",
        )

        if not verify_owner_password(
            password,
            owner_password_hash,
        ):

            await limiter.record_failure(
                key
            )

            return _error_page(
                "Invalid credentials.",
                status_code=401,
            )

        await limiter.record_success(
            key
        )

        try:
            redirect_url = await (
                provider
                .approve_authorization(
            request_id
            )
        )

        except AuthorizeError as exc:

            logger.warning(
                "OAuth authorization rejected: "
                "error=%s description=%s",
                exc.error,
                exc.error_description,
        )

            return _error_page(
                "Authorization request is invalid "
                "or expired."
            )

        except Exception:

            logger.exception(
            "Unexpected error while approving "
            "OAuth authorization."
        )

            return _error_page(
            "Internal authorization error.",
            status_code=500,
            )

        return RedirectResponse(
            redirect_url,
            status_code=303,
            headers=BASE_SECURITY_HEADERS,
        )