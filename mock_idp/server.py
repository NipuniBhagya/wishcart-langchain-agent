"""OFFLINE REHEARSAL MOCK - NOT ThunderID.

A tiny stand-in that speaks the same OAuth endpoints the demo uses
(/oauth2/token, /oauth2/authorize, /oauth2/jwks) and issues tokens shaped
like ThunderID's (sub, act.sub, aud, scope, client_id). Use it to rehearse
without a ThunderID instance, or as a stage fallback if your instance fails.

Run:  uvicorn mock_idp.server:app --port 8091
Then: THUNDERID_BASE_URL=http://localhost:8091  (see .env.example)
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
import uuid
from urllib.parse import urlencode

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Form, Header, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

ISSUER = "http://localhost:8091"
AGENT = {"client_id": "gift-agent", "secret": "demo-secret",
         "id": "a9f3c2e1-agent-4d7b-9c11-6f0e2b8d4a55", "permissions": {"catalog:read"}}
USER = {"id": "u71b0d42-user-4e9a-8f3c-2d5a1c9e7b60", "username": "nipuni",
        "permissions": {"orders:create", "orders:read"}}
RESOURCE_SCOPES = {"https://api.wishcart.local": {"catalog:read", "orders:create", "orders:read", "giftcards:purchase"}}

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "mock-" + uuid.uuid4().hex[:8]
CODES: dict[str, dict] = {}
PENDING: dict[str, dict] = {}

app = FastAPI(title="MOCK identity provider (rehearsal only)")


def check_client(authorization: str | None):
    try:
        cid, secret = base64.b64decode(authorization.split()[1]).decode().split(":", 1)
    except Exception:
        raise HTTPException(401, {"error": "invalid_client"})
    if cid != AGENT["client_id"] or secret != AGENT["secret"]:
        raise HTTPException(401, {"error": "invalid_client"})


def issue(sub: str, resource: str, scopes: set[str], act: str | None = None) -> dict:
    now = int(time.time())
    claims = {"iss": ISSUER, "sub": sub, "aud": resource, "client_id": AGENT["client_id"],
              "scope": " ".join(sorted(scopes)), "iat": now, "nbf": now, "exp": now + 900,
              "jti": uuid.uuid4().hex}
    if act:
        claims["act"] = {"sub": act}
    token = jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": KID, "typ": "at+jwt"})
    return {"access_token": token, "token_type": "Bearer", "expires_in": 900, "scope": claims["scope"]}


@app.get("/oauth2/jwks")
def jwks():
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True)
    return {"keys": [{**jwk, "kid": KID, "use": "sig", "alg": "RS256"}]}


@app.post("/oauth2/token")
def token(authorization: str | None = Header(None), grant_type: str = Form(...), scope: str = Form(""),
          resource: str = Form(""), code: str = Form(""), code_verifier: str = Form(""),
          redirect_uri: str = Form("")):
    check_client(authorization)
    if grant_type == "client_credentials":
        if resource not in RESOURCE_SCOPES:
            raise HTTPException(400, {"error": "invalid_target"})
        granted = set(scope.split()) & AGENT["permissions"] & RESOURCE_SCOPES[resource]
        return issue(AGENT["id"], resource, granted)
    if grant_type == "authorization_code":
        grant = CODES.pop(code, None)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
        if not grant or grant["challenge"] != challenge or grant["redirect_uri"] != redirect_uri:
            raise HTTPException(400, {"error": "invalid_grant"})
        return issue(USER["id"], grant["resource"], grant["scopes"], act=AGENT["id"])
    raise HTTPException(400, {"error": "unsupported_grant_type"})


@app.get("/oauth2/authorize", response_class=HTMLResponse)
def authorize(client_id: str, redirect_uri: str, scope: str, state: str, code_challenge: str,
              resource: str = "", response_type: str = "code", code_challenge_method: str = "S256",
              prompt: str = ""):
    if client_id != AGENT["client_id"]:
        raise HTTPException(400, "unknown client")
    rid = secrets.token_urlsafe(12)
    PENDING[rid] = {"redirect_uri": redirect_uri, "state": state, "challenge": code_challenge, "resource": resource}
    perms = [s for s in scope.split() if ":" in s]
    boxes = "".join(f"<label><input type=checkbox name=perm value='{p}' checked> <code>{p}</code></label>" for p in perms)
    return f"""<!doctype html><body style="font-family:system-ui;background:#0B1020;color:#E8ECF5;display:grid;place-items:center;min-height:95vh">
<form method=post action=/oauth2/authorize/submit style="background:#121A30;padding:28px 32px;border-radius:16px;width:380px;display:grid;gap:12px">
<div style="font-size:12px;color:#F87171;letter-spacing:1px">MOCK IDP · REHEARSAL ONLY</div>
<h2 style="margin:0">Sign in</h2>
<input name=username value="{USER['username']}" style="padding:10px;border-radius:8px;border:1px solid #25314F;background:#0B1020;color:#E8ECF5">
<input name=password type=password value="password" style="padding:10px;border-radius:8px;border:1px solid #25314F;background:#0B1020;color:#E8ECF5">
<p style="margin:8px 0 0"><b>Holiday Gift Agent</b> (an AI agent) wants to act on your behalf:</p>{boxes}
<input type=hidden name=rid value="{rid}">
<div style="display:flex;gap:10px"><button name=decision value=allow style="flex:1;padding:10px;background:#FFC233;border:0;border-radius:8px;font-weight:700">Allow</button>
<button name=decision value=deny style="flex:1;padding:10px;border-radius:8px">Deny</button></div></form></body>"""


@app.post("/oauth2/authorize/submit")
def submit(rid: str = Form(...), decision: str = Form(...), perm: list[str] = Form(default=[])):
    req = PENDING.pop(rid, None)
    if not req:
        raise HTTPException(400, "expired")
    if decision != "allow":
        return RedirectResponse(f"{req['redirect_uri']}?{urlencode({'error': 'access_denied', 'state': req['state']})}", 302)
    code = secrets.token_urlsafe(16)
    scopes = set(perm) & USER["permissions"] & RESOURCE_SCOPES.get(req["resource"], set())
    CODES[code] = {**req, "scopes": scopes}
    return RedirectResponse(f"{req['redirect_uri']}?{urlencode({'code': code, 'state': req['state']})}", 302)
