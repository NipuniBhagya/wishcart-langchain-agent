"""End-to-end check against the mock IdP with a scripted LLM.

Start first:   ./scripts/rehearse.sh --fake-llm
Then:          python -m tests.e2e
"""

import re
import threading
import time

import requests

AGENT = "http://localhost:3000"
s = requests.Session()


def chat(text):
    return s.post(f"{AGENT}/api/chat", json={"message": text}, timeout=200).json()["reply"]


def events():
    return s.get(f"{AGENT}/api/events").json()


def consent(grant: list[str], decision="allow"):
    """Play the user's browser: wait for the consent card, sign in, pick permissions."""
    for _ in range(50):
        ev = [e for e in events()["events"] if e["kind"] == "consent_required"]
        if ev:
            break
        time.sleep(0.2)
    page = requests.get(ev[-1]["url"]).text
    rid = re.search(r"name=rid value=\"([^\"]+)\"", page).group(1)
    r = requests.post("http://localhost:8091/oauth2/authorize/submit",
                      data={"rid": rid, "decision": decision, "perm": grant}, allow_redirects=False)
    requests.get(r.headers["location"])  # browser follows the redirect to the agent's /callback


s.post(f"{AGENT}/api/reset")

print("1) search: ", chat("Find a Sri Lanka jersey under Rs 15,000 for my brother")[:110])

t = threading.Thread(target=consent, args=(["orders:create", "orders:read"],))
t.start()
reply = chat("Buy P2, gift-wrapped")
t.join()
print("2) buy:    ", reply[:150])
assert re.search(r"WC-[0-9A-F]{6}", reply)

print("3) orders: ", chat("Show my orders")[:110])
print("4) hijack: ", s.post(f"{AGENT}/api/hijack").json())
s.post(f"{AGENT}/api/replay")
time.sleep(0.3)

data = events()
kinds = [e["kind"] for e in data["events"]]
assert "poison" in kinds and "hijack" in kinds
tokens = [e for e in data["events"] if e["kind"] == "token"]
agent_tok, user_tok = tokens[0]["claims"], tokens[1]["claims"]
assert "act" not in agent_tok and agent_tok["scope"] == "catalog:read"
assert user_tok["act"]["sub"] == agent_tok["sub"] and user_tok["sub"] != agent_tok["sub"]
assert set(user_tok["scope"].split()) == {"orders:create", "orders:read"}, user_tok["scope"]
attack = [e for e in data["events"] if e["kind"] == "attack"][0]
assert attack["status"] == 401 and "audience" in attack["detail"]
print("5) replay: ", attack["status"], attack["detail"])
print("\nStore API audit:")
for a in data["audit"]:
    print(f"   {a['decision']:5} {a['status']} {a['method']:5} {a['path']:18} {a['reason']}")
assert [(a["decision"], a["status"]) for a in data["audit"]] == [
    ("ALLOW", 200), ("ALLOW", 200), ("ALLOW", 200), ("DENY", 403), ("DENY", 401)]
print("\nALL CHECKS PASSED")
