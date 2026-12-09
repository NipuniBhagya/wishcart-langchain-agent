"""A deliberately small ThunderID OAuth client for the demo agent.

It covers the two postures an agent needs:

* acting on its own   -> client_credentials grant   (token: sub = agent)
* acting for a user   -> authorization_code + PKCE  (token: sub = user, act.sub = agent)

ThunderID adds the `act` claim automatically when the OAuth client is a
registered *agent*, so no separate token-exchange step is needed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import tempfile
import time
from dataclasses import dataclass, field
from urllib.parse import quote_plus, urlencode

import requests
from requests.adapters import HTTPAdapter


def decode_claims(jwt: str) -> dict:
    """Decode a JWT payload WITHOUT verifying it. Display/logging only."""
    try:
        payload = jwt.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception:  # noqa: BLE001 - opaque tokens are fine, we just can't show them
        return {}


@dataclass
class Token:
    access_token: str
    expires_at: float
    claims: dict = field(default_factory=dict)

    @property
    def scopes(self) -> set[str]:
        return set(self.claims.get("scope", "").split())

    def is_valid(self) -> bool:
        return time.time() < self.expires_at - 30


@dataclass
class PendingAuthorization:
    url: str
    state: str
    verifier: str


class ThunderIDError(RuntimeError):
    pass


class _ServerNameAdapter(HTTPAdapter):
    """Verify TLS against a fixed host name (e.g. the cert's "localhost") while
    connecting to another address (e.g. host.k3d.internal from inside a cluster)."""

    def __init__(self, server_name: str, **kwargs):
        self._server_name = server_name
        super().__init__(**kwargs)

    def init_poolmanager(self, *args, **kwargs):
        kwargs["server_hostname"] = self._server_name
        kwargs["assert_hostname"] = self._server_name
        super().init_poolmanager(*args, **kwargs)


def _ca_bundle_from_env() -> str | None:
    """A CA bundle path, or one written from PEM text in an env var (handy for
    platform secrets, where mounting a file is awkward)."""
    path = os.environ.get("THUNDERID_CA_BUNDLE")
    if path:
        return path
    pem = os.environ.get("THUNDERID_CA_PEM")
    if not pem and os.environ.get("THUNDERID_CA_PEM_B64"):
        pem = base64.b64decode(os.environ["THUNDERID_CA_PEM_B64"]).decode()
    if not pem:
        return None
    target = os.path.join(tempfile.gettempdir(), "thunderid-ca.pem")
    with open(target, "w") as fh:
        fh.write(pem.replace("\\n", "\n"))
    return target


class ThunderIDClient:
    def __init__(self, base_url: str, client_id: str, client_secret: str, ca_bundle: str | None = None,
                 backchannel_url: str | None = None, tls_server_name: str | None = None):
        # base_url: what the user's BROWSER uses (authorize endpoint).
        # backchannel_url: what THIS PROCESS uses for /oauth2/token; differs when the
        # agent runs inside a cluster and ThunderID runs on the host.
        self.base_url = base_url.rstrip("/")
        self.backchannel_url = (backchannel_url or base_url).rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        # requests: verify=True uses public CAs; a path trusts a local self-signed cert.
        self.verify: bool | str = ca_bundle or True
        self.session = requests.Session()
        if tls_server_name:
            self.session.mount("https://", _ServerNameAdapter(tls_server_name))

    @classmethod
    def from_env(cls) -> "ThunderIDClient":
        return cls(
            os.environ["THUNDERID_BASE_URL"],
            os.environ["AGENT_CLIENT_ID"],
            os.environ["AGENT_CLIENT_SECRET"],
            _ca_bundle_from_env(),
            os.environ.get("THUNDERID_BACKCHANNEL_URL") or None,
            os.environ.get("THUNDERID_TLS_SERVER_NAME") or None,
        )

    # -- low level -----------------------------------------------------------------
    def _post(self, path: str, data: dict) -> dict:
        basic = base64.b64encode(
            f"{quote_plus(self.client_id)}:{quote_plus(self.client_secret)}".encode()
        ).decode()
        response = self.session.post(
            f"{self.backchannel_url}{path}",
            data=data,
            headers={"Authorization": f"Basic {basic}", "Accept": "application/json"},
            verify=self.verify,
            timeout=30,
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise ThunderIDError(f"{path} -> HTTP {response.status_code}: {response.text[:300]}")
        return response.json()

    @staticmethod
    def _token(payload: dict) -> Token:
        access_token = payload["access_token"]
        return Token(
            access_token=access_token,
            expires_at=time.time() + int(payload.get("expires_in", 300)),
            claims=decode_claims(access_token),
        )

    # -- posture 1: the agent acts as itself -----------------------------------------
    def agent_token(self, resource: str, scope: str) -> Token:
        """client_credentials. `resource` (RFC 8707) locks the token's audience."""
        return self._token(self._post("/oauth2/token", {
            "grant_type": "client_credentials",
            "resource": resource,
            "scope": scope,
        }))

    # -- posture 2: the agent acts for a user ----------------------------------------
    def authorization_request(self, redirect_uri: str, resource: str, scope: str) -> PendingAuthorization:
        verifier = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(24)
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": scope,
            "resource": resource,
            "state": state,
            "prompt": "consent",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return PendingAuthorization(f"{self.base_url}/oauth2/authorize?{urlencode(params)}", state, verifier)

    def user_token(self, code: str, verifier: str, redirect_uri: str, resource: str) -> Token:
        """Exchange the code. The issued token: sub = user, act.sub = this agent."""
        return self._token(self._post("/oauth2/token", {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
            "resource": resource,
        }))
