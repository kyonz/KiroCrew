"""The ``/connect`` pages: sign in, then allow a Kiro Crew client to use the account.

Server-rendered and script-free, so they work with the portal off
(``hosted_ui: false``), on a phone, and under the server's
``default-src 'self'`` policy: the look is one stylesheet this module serves at
:data:`STYLE_PATH`, the mark is the dashboard's Kiro ghost (or the
organization's logo). The flow and every check are :mod:`.connect`'s; this
module only draws it.

* ``GET /connect`` checks the request first (a bad ``redirect_uri`` gets an
  error page, never a redirect). Signed out, it offers this server's sign-in
  ways (each identity provider, the password form, the developer sign-in) and
  comes back to the same address. Signed in, it asks
  "Allow <client> to use your account?".
* ``POST /connect/approve`` (form: the request's fields, ``csrf``,
  ``decision``) needs the session, its CSRF value and this server's ``Origin``.
  Allow sends the browser to ``redirect_uri`` with ``code`` and ``state``, or for
  the paste-a-code value shows the code; Deny sends ``error=access_denied``.
"""

from __future__ import annotations

import base64
import html
import secrets
from typing import Optional
from urllib.parse import urlencode

from aiohttp import web

from kiro_crew.private_crews.config import ServerConfig
from kiro_crew.private_crews.connect import (
    CODE_TTL_SECONDS,
    ConnectRefused,
    ConnectRequest,
    check_request,
    codes_of,
)
from kiro_crew.private_crews.context import MEMBER_KEY, context_of
from kiro_crew.private_crews.store import Member, WebSession
from kiro_crew.private_crews.web_auth import SESSION_KEY, same_origin

CONNECT_PATH = "/connect"
APPROVE_PATH = "/connect/approve"
STYLE_PATH = "/connect/style.css"
_NO_STORE = {"Cache-Control": "no-store"}
_DEFAULT_ACCENT = "#8e48ff"

#: The dashboard's Kiro ghost mark (``website/src/assets/kiro-ghost-mark.svg``), drawn white.
_GHOST_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="210 80 805 1030" fill="none" '
    'stroke="#fff" stroke-width="80" stroke-linejoin="round"><path d="M398.554 818.914C316.315 '
    "1001.03 491.477 1046.74 620.672 940.156C658.687 1059.66 801.052 970.473 852.234 877.795C964"
    ".787 673.567 919.318 465.357 907.64 422.374C827.637 129.443 427.623 128.946 358.8 423.865C3"
    "42.651 475.544 342.402 534.18 333.458 595.051C328.986 625.86 325.507 645.488 313.83 677.785C"
    "306.873 696.424 297.68 712.819 282.773 740.645C259.915 783.881 269.604 867.113 387.87 823.88"
    '3L399.051 818.914H398.554Z"/><path fill="#fff" stroke="none" d="M636.123 549.353C603.328 54'
    "9.353 598.359 510.097 598.359 486.742C598.359 465.623 602.086 448.977 609.293 438.293C615.50"
    "4 428.852 624.697 424.131 636.123 424.131C647.555 424.131 657.492 428.852 664.447 438.541C67"
    "2.398 449.474 676.623 466.12 676.623 486.742C676.623 525.998 661.471 549.353 636.375 549.353"
    'H636.123Z"/><path fill="#fff" stroke="none" d="M771.24 549.353C738.445 549.353 733.477 510.0'
    "97 733.477 486.742C733.477 465.623 737.203 448.977 744.41 438.293C750.621 428.852 759.814 42"
    "4.131 771.24 424.131C782.672 424.131 792.609 428.852 799.564 438.541C807.516 449.474 811.74 4"
    '66.12 811.74 486.742C811.74 525.998 796.588 549.353 771.492 549.353H771.24Z"/></svg>'
)
_GHOST_URI = "data:image/svg+xml;base64," + base64.b64encode(_GHOST_SVG.encode()).decode()

#: The dashboard's own tokens (``website/src/index.css``), light and dark.
STYLE = """
:root{--bg:#f6f6f8;--card:#fff;--text:#1d1d22;--muted:#6b6b76;--border:#e4e4ea;
--accent:var(--brand,#8e48ff);--accent-fg:#fff;--subtle:rgba(142,72,255,.1);--danger:#c62f3a}
@media (prefers-color-scheme:dark){:root{--bg:#121216;--card:#1b1b21;--text:#ececf1;
--muted:#9a9aa6;--border:#2c2c35;--subtle:rgba(142,72,255,.18);--danger:#ff6b76}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:var(--bg);color:var(--text);padding:24px 16px;
font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif}
main{width:100%;max-width:420px}
.card{background:var(--card);border:1px solid var(--border);border-radius:14px;
padding:28px 24px;box-shadow:0 8px 30px rgba(0,0,0,.06)}
.lockup{display:flex;align-items:center;gap:10px;margin-bottom:20px}
.mark{width:36px;height:36px;border-radius:10px;background:var(--accent);display:grid;
place-items:center;flex-shrink:0}
.mark img{width:22px;height:22px}
.logo{max-height:36px;max-width:160px}
.product{font-weight:600;font-size:15px}
h1{font-size:19px;line-height:1.3;margin:0 0 8px}
p{margin:0 0 12px;color:var(--muted)}
.who{display:flex;gap:10px;align-items:center;padding:10px 12px;border:1px solid var(--border);
border-radius:10px;margin:16px 0}
.avatar{width:32px;height:32px;border-radius:50%;background:var(--subtle);color:var(--accent);
display:grid;place-items:center;font-weight:600}
.who strong{display:block;color:var(--text)}
.who span{color:var(--muted);font-size:12px}
ul.can{margin:0 0 16px;padding-left:18px;color:var(--muted)}
ul.can li{margin:2px 0}
.row{display:flex;gap:8px;margin-top:8px}
.btn{flex:1;display:inline-flex;justify-content:center;align-items:center;min-height:40px;
padding:8px 14px;border-radius:8px;border:1px solid var(--border);background:var(--card);
color:var(--text);font:inherit;font-weight:500;text-decoration:none;cursor:pointer}
.btn.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-fg)}
.btn:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.stack{display:flex;flex-direction:column;gap:8px}
label{display:block;font-size:12px;color:var(--muted);margin:10px 0 4px}
input{width:100%;min-height:40px;padding:8px 10px;border-radius:8px;border:1px solid
var(--border);background:var(--bg);color:var(--text);font:inherit}
.or{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:12px;margin:16px 0 6px}
.or:before,.or:after{content:"";flex:1;border-top:1px solid var(--border)}
.code{font:600 26px/1.2 ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:2px;
text-align:center;padding:16px;border-radius:10px;background:var(--subtle);color:var(--text);
user-select:all;margin:12px 0;word-break:break-all}
.error{color:var(--danger)}
.foot{margin-top:14px;font-size:12px;color:var(--muted);text-align:center}
"""


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _lockup(config: ServerConfig) -> str:
    branding = config.branding
    name = branding.product_name
    if branding.logo_url:
        mark = f'<img class="logo" src="{_esc(branding.logo_url)}" alt="">'
    else:
        mark = f'<span class="mark"><img src="{_GHOST_URI}" alt=""></span>'
    return f'<div class="lockup">{mark}<span class="product">{_esc(name)}</span></div>'


def _page(config: ServerConfig, title: str, body: str, status: int = 200) -> web.Response:
    accent = config.branding.accent_color or _DEFAULT_ACCENT
    document = (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{_esc(title)}</title>"
        f'<link rel="stylesheet" href="{STYLE_PATH}?accent={_esc(accent.lstrip("#"))}">'
        f'</head><body><main><div class="card">{_lockup(config)}{body}</div>'
        "</main></body></html>"
    )
    return web.Response(status=status, text=document, content_type="text/html", headers=_NO_STORE)


def _error(config: ServerConfig, message: str, status: int = 400) -> web.Response:
    body = (
        "<h1>This connection can't continue</h1>"
        f'<p class="error">{_esc(message)}</p>'
        "<p>Go back to the app and start connecting again.</p>"
    )
    return _page(config, "Can't connect", body, status)


async def style(request: web.Request) -> web.Response:
    """The pages' stylesheet; ``?accent=rrggbb`` (the server's own accent) sets the brand color."""
    accent = request.query.get("accent", "")
    brand = (
        f":root{{--brand:#{accent}}}"
        if len(accent) == 6 and all(c in "0123456789abcdefABCDEF" for c in accent)
        else ""
    )
    return web.Response(
        text=brand + STYLE,
        content_type="text/css",
        headers={"Cache-Control": "public, max-age=300"},
    )


def _hidden(request_fields: dict[str, str]) -> str:
    return "".join(
        f'<input type="hidden" name="{_esc(k)}" value="{_esc(v)}">'
        for k, v in request_fields.items()
    )


def _sign_in_body(config: ServerConfig, connect: ConnectRequest, back: str) -> str:
    auth = config.auth
    parts = [
        f"<h1>Sign in to connect {_esc(connect.client)}</h1>",
        f"<p>Sign in to {_esc(config.branding.product_name)}, then choose whether "
        f"{_esc(connect.client)} may use your account.</p>",
        '<div class="stack">',
    ]
    for provider in auth.providers:
        link = "/auth/login?" + urlencode({"provider": provider.id, "next": back})
        parts.append(
            f'<a class="btn primary" href="{_esc(link)}">Continue with {_esc(provider.name)}</a>'
        )
    parts.append("</div>")
    hidden_next = f'<input type="hidden" name="next" value="{_esc(back)}">'
    if auth.local_login:
        if auth.providers:
            parts.append('<div class="or">or</div>')
        parts.append(
            '<form method="post" action="/auth/password">'
            '<label for="u">Username or email</label>'
            '<input id="u" name="username" autocomplete="username" required>'
            '<label for="p">Password</label>'
            '<input id="p" name="password" type="password" autocomplete="current-password" '
            "required>"
            f'{hidden_next}<div class="row"><button class="btn primary" type="submit">'
            "Sign in</button></div></form>"
        )
    if auth.dev_login:
        parts.append(
            '<div class="or">developer sign-in</div>'
            '<form method="post" action="/auth/dev-login">'
            '<label for="e">Email</label><input id="e" name="email" type="email" required>'
            '<label for="n">Name</label><input id="n" name="name">'
            f'{hidden_next}<div class="row"><button class="btn" type="submit">'
            "Sign in</button></div></form>"
        )
    return "".join(parts)


def _consent_body(config: ServerConfig, connect: ConnectRequest, member: Member, csrf: str) -> str:
    initial = (member.name or member.email or "?")[:1].upper()
    where = (
        "You'll get a code to type into it."
        if connect.is_oob
        else "You'll go back to it once you choose."
    )
    return (
        f"<h1>Allow {_esc(connect.client)} to use your account?</h1>"
        f"<p>{_esc(connect.client)} is asking to connect to "
        f"{_esc(config.branding.product_name)}. {where}</p>"
        f'<div class="who"><span class="avatar" aria-hidden="true">{_esc(initial)}</span>'
        f"<div><strong>{_esc(member.name or member.email)}</strong>"
        f"<span>{_esc(member.email)}</span></div></div>"
        "<p>It will be able to:</p>"
        '<ul class="can"><li>List the Crews you own and the Crews shared with you</li>'
        "<li>Open them as you</li></ul>"
        f'<form method="post" action="{APPROVE_PATH}">{_hidden(connect.fields())}'
        f'<input type="hidden" name="csrf" value="{_esc(csrf)}">'
        '<div class="row"><button class="btn" type="submit" name="decision" value="deny">'
        "Cancel</button>"
        '<button class="btn primary" type="submit" name="decision" value="allow">'
        "Allow</button></div></form>"
        '<p class="foot">You can revoke it any time under Keys and tokens.</p>'
    )


def _member_and_session(request: web.Request) -> tuple[Optional[Member], Optional[WebSession]]:
    member = request.get(MEMBER_KEY)
    session = request.get(SESSION_KEY)
    if not isinstance(member, Member) or not isinstance(session, WebSession):
        return None, None
    return member, session


async def connect_page(request: web.Request) -> web.Response:
    """``GET /connect``: sign in if needed, then ask whether the client may connect."""
    ctx = context_of(request.app)
    try:
        connect = check_request(ctx.config, request.query)
    except ConnectRefused as exc:
        return _error(ctx.config, exc.message)
    member, session = _member_and_session(request)
    if member is None or session is None:
        back = CONNECT_PATH + "?" + urlencode(connect.fields())
        return _page(
            ctx.config,
            f"Sign in to connect {connect.client}",
            _sign_in_body(ctx.config, connect, back),
        )
    return _page(
        ctx.config,
        f"Allow {connect.client}?",
        _consent_body(ctx.config, connect, member, session.csrf),
    )


def _with_query(uri: str, params: dict[str, str]) -> str:
    joiner = "&" if "?" in uri else "?"
    return uri + joiner + urlencode(params)


async def approve(request: web.Request) -> web.StreamResponse:
    """``POST /connect/approve``: the person's choice, from the consent form."""
    ctx = context_of(request.app)
    form = await request.post()
    fields = {k: v for k, v in form.items() if isinstance(v, str)}
    try:
        connect = check_request(ctx.config, fields)
    except ConnectRefused as exc:
        return _error(ctx.config, exc.message)
    member, session = _member_and_session(request)
    sent = fields.get("csrf", "")
    if (
        member is None
        or session is None
        or not same_origin(request, ctx.config)
        or not sent
        or not secrets.compare_digest(sent.encode(), session.csrf.encode())
    ):
        await ctx.store.call(ctx.audit, "connect", "connect.refused", reason="approval_refused")
        return _error(
            ctx.config, "This approval did not come from your signed-in browser.", status=403
        )
    if fields.get("decision") != "allow":
        await ctx.store.call(ctx.audit, member, "connect.deny", "", client=connect.client)
        if connect.is_oob:
            body = (
                f"<h1>{_esc(connect.client)} was not connected</h1>"
                "<p>You can close this page.</p>"
            )
            return _page(ctx.config, "Not connected", body)
        return web.Response(
            status=303,
            headers={
                "Location": _with_query(
                    connect.redirect_uri, {"error": "access_denied", "state": connect.state}
                ),
                **_NO_STORE,
            },
        )
    code = codes_of(ctx).issue(member.id, connect)
    await ctx.store.call(
        ctx.audit, member, "connect.approve", "", client=connect.client, oob=connect.is_oob
    )
    if connect.is_oob:
        minutes = CODE_TTL_SECONDS // 60
        body = (
            f"<h1>Enter this code in {_esc(connect.client)}</h1>"
            f'<div class="code" data-testid="connect-code">{_esc(code)}</div>'
            f"<p>It works once, for {minutes} minutes. Don't share it.</p>"
        )
        return _page(ctx.config, "Your connect code", body)
    return web.Response(
        status=303,
        headers={
            "Location": _with_query(connect.redirect_uri, {"code": code, "state": connect.state}),
            **_NO_STORE,
        },
    )


def install(app: web.Application, ctx: object) -> None:
    """Register the connect pages and their stylesheet."""
    del ctx
    app.router.add_get(CONNECT_PATH, connect_page)
    app.router.add_post(APPROVE_PATH, approve)
    app.router.add_get(STYLE_PATH, style)
