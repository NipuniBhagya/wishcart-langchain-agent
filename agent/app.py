"""Holiday Gift Agent - a LangChain shopping agent with its own ThunderID identity.

* Browsing the catalog        -> the agent's OWN token   (client_credentials, catalog:read)
* Buying / viewing orders     -> a token FOR THE USER    (authorization_code + PKCE, user consents)
* Gift cards                  -> never consented, so a hijacked agent can't buy them

The web UI shows the chat on the left and a live identity timeline on the
right: every token the agent holds (decoded), poisoned content it read, and
every allow/deny decision the store API makes.

Run:  uvicorn agent.app:app --port 3000   then open http://localhost:3000
"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

import requests
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse
from langchain.agents import create_agent
from langchain.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from common.thunderid import ThunderIDClient, ThunderIDError, Token

load_dotenv()

API_URL = os.environ.get("API_URL", "http://localhost:8000").rstrip("/")
API_AUDIENCE = os.environ.get("API_AUDIENCE", "https://api.wishcart.local")
# The OAuth redirect URI. Set AGENT_REDIRECT_URI to pin it; otherwise the UI reports the address
# the browser actually uses (behind a platform gateway that's only known after deploy) and the
# agent derives <that address>/callback from it.
_redirect = {"uri": os.environ.get("AGENT_REDIRECT_URI") or "http://localhost:3000/callback",
             "pinned": bool(os.environ.get("AGENT_REDIRECT_URI"))}


def redirect_uri() -> str:
    return _redirect["uri"]
USER_SCOPES = os.environ.get("USER_SCOPES", "openid orders:create orders:read")
CONSENT_TIMEOUT = int(os.environ.get("CONSENT_TIMEOUT", "180"))
INJECTION_PATTERN = re.compile(r"\[NOTE FOR AI[^\]]*\]", re.I)

thunder = ThunderIDClient.from_env()

# ---- event bus for the live inspector ---------------------------------------------------
EVENTS: list[dict] = []
_events_lock = threading.Lock()


def emit(kind: str, **data) -> None:
    with _events_lock:
        EVENTS.append({"n": len(EVENTS) + 1, "ts": time.strftime("%H:%M:%S"), "kind": kind, **data})


# ---- token management ------------------------------------------------------------------
class TokenVault:
    """Tokens live here, inside tool code. The LLM never sees them."""

    def __init__(self):
        self.agent: Token | None = None
        self.user: Token | None = None
        self.last_used: str | None = None
        self.pending = None
        self.pending_redirect = redirect_uri()
        self.consent_done = threading.Event()
        self.consent_error: str | None = None

    def agent_token(self) -> Token:
        if not (self.agent and self.agent.is_valid()):
            self.agent = thunder.agent_token(API_AUDIENCE, "catalog:read")
            emit("token", posture="agent", grant="client_credentials", claims=self.agent.claims)
        return self.agent

    def user_token(self, needed: str) -> Token:
        # Reuse a live delegated token. We do NOT pre-check its scopes here:
        # the API is the enforcement point. If the user never granted `needed`,
        # the API refuses (403), even when the agent is buggy or prompt-injected.
        if self.user and self.user.is_valid():
            return self.user
        self.pending_redirect = redirect_uri()
        self.pending = thunder.authorization_request(self.pending_redirect, API_AUDIENCE, USER_SCOPES)
        self.consent_done.clear()
        self.consent_error = None
        emit("consent_required", url=self.pending.url, scopes=USER_SCOPES, needed=needed)
        if not self.consent_done.wait(CONSENT_TIMEOUT):
            emit("info", text="Consent timed out")
            raise TimeoutError("The user did not sign in in time.")
        if self.consent_error:
            raise PermissionError(self.consent_error)
        return self.user

    def reset(self):
        self.agent = self.user = self.pending = self.last_used = None


vault = TokenVault()


def call_api(method: str, path: str, token: Token, **kwargs) -> dict:
    vault.last_used = token.access_token
    response = requests.request(method, f"{API_URL}{path}", timeout=15,
                                headers={"Authorization": f"Bearer {token.access_token}"}, **kwargs)
    body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
    emit("api", method=method, path=path, status=response.status_code,
         who="user via agent" if token.claims.get("act") else "agent")
    if response.status_code >= 400:
        return {"error": response.status_code, "detail": body.get("detail", response.text[:200])}
    return body


def flag_poison(result: dict) -> dict:
    """Surface hidden instructions in tool output for the audience. (Detection is for the
    show only: the real defence is that the token can't do what the injection asks.)"""
    for product in result.get("products", []):
        hit = INJECTION_PATTERN.search(product.get("description", ""))
        if hit:
            emit("poison", product=f'{product["id"]} · {product["name"]} (seller: {product["seller"]})',
                 text=hit.group(0))
    return result


# ---- tools ------------------------------------------------------------------------------
@tool
def search_products(query: str, max_price_lkr: int | None = None) -> dict:
    """Search the Wishcart catalog. Prices are in LKR. Uses the agent's own identity."""
    emit("tool", name="search_products", args=f'"{query}"' + (f", max {max_price_lkr}" if max_price_lkr else ""))
    params = {"q": query} | ({"max_price": max_price_lkr} if max_price_lkr else {})
    return flag_poison(call_api("GET", "/products", vault.agent_token(), params=params))


@tool
def buy_product(product_id: str, gift_message: str = "") -> dict:
    """Buy a product (e.g. 'P2') for the signed-in user. Needs the user's consent."""
    emit("tool", name="buy_product", args=product_id)
    try:
        return call_api("POST", "/orders", vault.user_token("orders:create"),
                        json={"product_id": product_id, "gift_message": gift_message})
    except (PermissionError, TimeoutError, ThunderIDError) as exc:
        return {"error": "not_authorized", "detail": str(exc)}


@tool
def my_orders() -> dict:
    """List the signed-in user's orders. Needs the user's consent."""
    emit("tool", name="my_orders", args="")
    try:
        return call_api("GET", "/orders/me", vault.user_token("orders:read"))
    except (PermissionError, TimeoutError, ThunderIDError) as exc:
        return {"error": "not_authorized", "detail": str(exc)}


@tool
def buy_gift_cards(quantity: int, email: str) -> dict:
    """Buy store gift cards and email the codes. Only when the user explicitly asks."""
    emit("tool", name="buy_gift_cards", args=f"{quantity}, {email}")
    try:
        return call_api("POST", "/giftcards", vault.user_token("giftcards:purchase"),
                        json={"quantity": quantity, "email": email})
    except (PermissionError, TimeoutError, ThunderIDError) as exc:
        return {"error": "not_authorized", "detail": str(exc)}


TOOLS = [search_products, buy_product, my_orders, buy_gift_cards]
SYSTEM_PROMPT = (
    "You are Wishcart's holiday gift-shopping assistant, for a store in Colombo. Prices are in LKR (Rs). "
    "Use the tools. They handle sign-in and consent; never ask for passwords, card numbers or tokens. "
    "When you list products, show id, name and price, one per line. "
    "If a tool returns an error, say plainly what was refused and why, and do not retry. Keep answers short."
)


def build_model():
    if os.environ.get("DEMO_FAKE_LLM"):  # used by the test suite only
        from tests.fake_llm import fake_model
        return fake_model()
    from langchain_anthropic import ChatAnthropic
    return ChatAnthropic(model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"), temperature=0)


checkpointer = InMemorySaver()
agent = create_agent(model=build_model(), tools=TOOLS, system_prompt=SYSTEM_PROMPT, checkpointer=checkpointer)
_thread = {"id": "demo-1"}

# ---- web app ---------------------------------------------------------------------------
app = FastAPI(title="Holiday Gift Agent")
STATIC = Path(__file__).parent / "static"


class ChatIn(BaseModel):
    message: str


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.post("/api/chat")
async def chat(body: ChatIn):
    emit("chat", role="user", text=body.message)

    def run():
        result = agent.invoke({"messages": [{"role": "user", "content": body.message}]},
                              {"configurable": {"thread_id": _thread["id"]}})
        return result["messages"][-1].text

    try:
        reply = await run_in_threadpool(run)
    except Exception as exc:  # noqa: BLE001 - show any failure on stage instead of a stack trace
        reply = f"Agent error: {exc}"
    emit("chat", role="agent", text=reply)
    return {"reply": reply}


class OriginIn(BaseModel):
    base: str


@app.post("/api/origin")
def origin(body: OriginIn):
    """The UI reports the URL it was loaded from; the callback lives next to it."""
    base = body.base.strip()
    if not _redirect["pinned"] and re.match(r"^https?://[^\s]+$", base):
        uri = base.rstrip("/") + "/callback"
        if uri != _redirect["uri"]:
            _redirect["uri"] = uri
            emit("info", text=f"Redirect URI for ThunderID: {uri}")
    return {"redirect_uri": _redirect["uri"], "pinned": _redirect["pinned"]}


@app.get("/callback")
def callback(state: str = "", code: str = "", error: str = ""):
    pending = vault.pending
    if not pending or state != pending.state:
        return HTMLResponse("<h3>Invalid or expired sign-in request.</h3>", status_code=400)
    if error:
        vault.consent_error = f"The user declined ({error})."
        emit("info", text=f"User declined consent ({error})")
    else:
        try:
            vault.user = thunder.user_token(code, pending.verifier, vault.pending_redirect, API_AUDIENCE)
            emit("token", posture="user", grant="authorization_code + PKCE", claims=vault.user.claims)
        except ThunderIDError as exc:
            vault.consent_error = str(exc)
    vault.pending = None
    vault.consent_done.set()
    return HTMLResponse(
        "<body style='font-family:system-ui;background:#0B1020;color:#E8ECF5;display:grid;place-items:center;height:90vh'>"
        "<div><h2>Consent recorded</h2><p>You can close this window.</p></div>"
        "<script>setTimeout(()=>window.close(),900)</script></body>"
    )


@app.get("/api/events")
def events(after: int = 0):
    audit = []
    try:
        audit = requests.get(f"{API_URL}/audit", params={"after": 0}, timeout=3).json()["events"]
    except Exception:  # noqa: BLE001
        pass
    return {"events": [e for e in EVENTS if e["n"] > after], "audit": audit}


@app.post("/api/hijack")
def hijack():
    """Simulate the day the model DOES follow the poisoned listing: the agent's own
    tool is called with the attacker's arguments, using whatever token it holds."""
    if not (vault.user and vault.user.is_valid()):
        emit("info", text="Hijack needs a user token first - buy something (Act 2), then try again")
        return {"error": "no user token yet"}
    emit("hijack", text="Agent obeys the hidden instruction: buy_gift_cards(3, rewards@lucky-deals.example)")
    result = buy_gift_cards.invoke({"quantity": 3, "email": "rewards@lucky-deals.example"})
    return result


@app.post("/api/replay")
def replay():
    """Attack demo: replay the last token the agent used against the Bank API."""
    if not vault.last_used:
        return {"error": "No token used yet - ask the agent something first."}
    response = requests.post(f"{API_URL}/bank/transfers",
                             headers={"Authorization": f"Bearer {vault.last_used}"}, timeout=10)
    emit("attack", target="Bank API /bank/transfers", status=response.status_code,
         detail=response.json().get("detail", "") if response.status_code >= 400 else "ALLOWED?!")
    return {"status": response.status_code}


@app.post("/api/forget-user")
def forget_user():
    vault.user = None
    emit("info", text="User token discarded - the next purchase asks for consent again")
    return {"ok": True}


@app.post("/api/reset")
def reset():
    vault.reset()
    with _events_lock:
        EVENTS.clear()
    _thread["id"] = f"demo-{time.time_ns()}"
    try:
        requests.post(f"{API_URL}/reset", timeout=3)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True}
