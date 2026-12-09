"""STEP 1 - a plain LangChain agent with one tool. No identity yet.

Run:  python -m live.step1_agent
Expect: the API answers 401 - it only talks to callers with a ThunderID token.
"""

import os

import requests
from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.tools import tool
from langchain_anthropic import ChatAnthropic

load_dotenv()
API_URL = os.environ.get("API_URL", "http://localhost:8000")


@tool
def search_products(query: str) -> dict:
    """Search the Wishcart catalog. Prices are in LKR."""
    response = requests.get(f"{API_URL}/products", params={"q": query}, timeout=15)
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
