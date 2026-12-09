"""STEP 2 - the agent gets its OWN identity from ThunderID (client_credentials).

New vs step 1: ~6 lines. The token is fetched inside the tool, so the LLM never sees it.
Run:  python -m live.step2_own_identity
Expect: 200 + a token whose sub is the agent and which has NO act claim.
"""

import json
import os

import requests
from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.tools import tool
from langchain_anthropic import ChatAnthropic

from common.thunderid import ThunderIDClient  # NEW

load_dotenv()
API_URL = os.environ.get("API_URL", "http://localhost:8000")
API_AUDIENCE = os.environ.get("API_AUDIENCE", "https://api.wishcart.local")
thunder = ThunderIDClient.from_env()  # NEW: agent client id + secret from .env


@tool
def search_products(query: str) -> dict:
    """Search the Wishcart catalog. Prices are in LKR."""
    token = thunder.agent_token(resource=API_AUDIENCE, scope="catalog:read")  # NEW
    print("  agent token claims:", json.dumps(
        {k: token.claims.get(k) for k in ("sub", "act", "aud", "scope")}))  # NEW (for the audience)
    response = requests.get(f"{API_URL}/products", params={"q": query}, timeout=15,
                            headers={"Authorization": f"Bearer {token.access_token}"})  # NEW
    return {"status": response.status_code, "body": response.json()}


agent = create_agent(
    model=ChatAnthropic(model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"), temperature=0),
    tools=[search_products],
    system_prompt="You are Wishcart's holiday gift-shopping assistant. Prices are in LKR. Use tools. Report errors plainly, do not retry.",
)

if __name__ == "__main__":
    question = "Find a Sri Lanka jersey under Rs 15,000 for my brother."
    print("You:  ", question)
    result = agent.invoke({"messages": [{"role": "user", "content": question}]})
    print("Agent:", result["messages"][-1].text)
