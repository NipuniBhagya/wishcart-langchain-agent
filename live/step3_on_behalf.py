"""STEP 3 - the agent acts ON BEHALF OF the user (authorization_code + PKCE).

New vs step 2: a buy_product tool that asks the user to sign in and consent.
ThunderID issues a token with sub = the user and act.sub = this agent.
Run:  python -m live.step3_on_behalf      (then open the printed URL)
"""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import requests
from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.tools import tool
from langchain_anthropic import ChatAnthropic

from common.thunderid import ThunderIDClient

load_dotenv()
API_URL = os.environ.get("API_URL", "http://localhost:8000")
API_AUDIENCE = os.environ.get("API_AUDIENCE", "https://api.wishcart.local")
REDIRECT_URI = os.environ.get("AGENT_REDIRECT_URI", "http://localhost:3000/callback")
thunder = ThunderIDClient.from_env()


def show(label, token):
    print(f"  {label}:", json.dumps({k: token.claims.get(k) for k in ("sub", "act", "aud", "scope")}))


def wait_for_callback(state: str) -> str:
    """Tiny one-shot HTTP server that catches the redirect and returns the code."""
    result = {}
    port = urlsplit(REDIRECT_URI).port or 80

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):
            params = parse_qs(urlsplit(self.path).query)
            ok = params.get("state", [""])[0] == state
            self.send_response(200 if ok else 400)
            self.end_headers()
            self.wfile.write(b"Consent recorded - back to the terminal." if ok else b"Bad state.")
            if ok:
                result.update(params)

        def log_message(self, *args):
            pass

    with HTTPServer(("localhost", port), Callback) as server:
        while not result:
            server.handle_request()
    if "error" in result:
        raise PermissionError("User declined consent.")
    return result["code"][0]


def get_user_token(scope: str):
    request = thunder.authorization_request(REDIRECT_URI, API_AUDIENCE, scope)          # PKCE + state
    print("\n  >> Sign in and review consent:\n ", request.url, "\n")
    code = wait_for_callback(request.state)
    return thunder.user_token(code, request.verifier, REDIRECT_URI, API_AUDIENCE)      # sub=user, act=agent


@tool
def search_products(query: str) -> dict:
    """Search the Wishcart catalog. Prices are in LKR."""
    token = thunder.agent_token(resource=API_AUDIENCE, scope="catalog:read")
    show("agent token", token)
    response = requests.get(f"{API_URL}/products", params={"q": query}, timeout=15,
                            headers={"Authorization": f"Bearer {token.access_token}"})
    return {"status": response.status_code, "body": response.json()}


@tool
def buy_product(product_id: str) -> dict:
    """Buy a product (e.g. 'P2') for the signed-in user."""
    try:
        token = get_user_token("openid orders:create")
    except PermissionError as exc:
        return {"error": str(exc)}
    show("user token ", token)
    response = requests.post(f"{API_URL}/orders", json={"product_id": product_id}, timeout=15,
                             headers={"Authorization": f"Bearer {token.access_token}"})
    return {"status": response.status_code, "body": response.json()}


agent = create_agent(
    model=ChatAnthropic(model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"), temperature=0),
    tools=[search_products, buy_product],
    system_prompt=("You are Wishcart's holiday gift-shopping assistant. Prices are in LKR. Use tools; they handle sign-in. "
                   "Never ask for passwords. Report errors plainly, do not retry."),
)

if __name__ == "__main__":
    question = "Buy P2, the retro Lions jersey, for my brother."
    print("You:  ", question)
    result = agent.invoke({"messages": [{"role": "user", "content": question}]})
    print("Agent:", result["messages"][-1].text)
