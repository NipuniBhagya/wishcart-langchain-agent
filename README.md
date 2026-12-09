# Building Secure AI Agents with LangChain — Holiday Gift Agent demo

A LangChain agent that **signs in, gets its own credentials, and calls protected APIs on a user's behalf**, with ThunderID handling identity.

A holiday gift-shopping agent: it browses a store as itself, buys a gift on your behalf after you consent, and then gets **hijacked by a poisoned product listing** (indirect prompt injection), and the token stops the damage.

```
 Browser UI (chat + live identity timeline)          http://localhost:3000
        │
        ▼
 Holiday Gift Agent (LangChain + Claude) ── client_credentials ───────►  ThunderID
        │   tokens stay inside tools      ── authorization_code + PKCE ─►  https://localhost:8090
        ▼
 Wishcart API (FastAPI)  ── verifies JWT via /oauth2/jwks, checks iss · aud · scope · act
                                                     http://localhost:8000
```

| Agent action | Token | Grant | Claims the API sees |
|---|---|---|---|
| Search the catalog | Agent's own | `client_credentials` | `sub` = agent, no `act`, `scope=catalog:read` |
| Buy a gift / view orders | For the user | `authorization_code` + PKCE (user consents) | `sub` = user, `act.sub` = agent, `scope=orders:create orders:read` |
| Buy gift cards (what the injection asks for) | same user token | — | `giftcards:purchase` was never consented → **403** |

ThunderID adds the `act` claim automatically because the OAuth client is a registered **agent**. No separate token-exchange step is needed.

## Layout

```
common/thunderid.py      ~120-line OAuth client: agent_token(), authorization_request(), user_token()
api/main.py              Wishcart API (one poisoned listing) + decoy Bank API + audit log
agent/app.py             LangChain agent + web server (chat, consent callback, inspector feed)
agent/static/index.html  stage UI: chat on the left, identity timeline + API decisions on the right
live/step1..3_*.py       the three files you build live on stage (terminal versions)
mock_idp/server.py       OFFLINE REHEARSAL MOCK. Not ThunderID. Same endpoints, for practice/fallback
tests/e2e.py             end-to-end check with a scripted LLM (no API key needed)
RUNBOOK.md               the minute-by-minute stage script
```

## 1. Run ThunderID

```bash
docker compose -f oci://ghcr.io/thunder-id/thunderid-quick-start:latest up
```

Console: https://localhost:8090/console. Export the local certificate next to `.env`:

```bash
openssl s_client -connect localhost:8090 -servername localhost </dev/null 2>/dev/null | openssl x509 -out thunderid.pem
```

## 2. Configure ThunderID (Console, ~5 minutes)

**Resource server.** *Resource servers* → create an **API** named `Wishcart API`, identifier `https://api.wishcart.local`, delimiter `:`.

| Resource (handle) | Actions | Permissions |
|---|---|---|
| `catalog` | `read` | `catalog:read` |
| `orders` | `create`, `read` | `orders:create`, `orders:read` |
| `giftcards` | `purchase` | `giftcards:purchase` (assign to nobody: it exists so the hijack has something to be refused) |

**User.** *Users* → create your shopper (for example `nipuni`) with a username, email and password.

**Roles.** *Roles* → create, then *Assignments* → *Add assignment*:

| Role | Permissions | Assign to |
|---|---|---|
| `Shopping Agent` | `catalog:read` | **Agent** → Holiday Gift Agent |
| `Shopper` | `orders:create`, `orders:read` | **User** → your shopper |

**Agent.** *Agents* → *Add agent* (use an onboarding flow built from the **Choose Mode** or **On Behalf of a User** template):

1. Name: `Holiday Gift Agent`. Model provider: Anthropic.
2. Select **Act on behalf of a signed-in user**. Authorized redirect URI: `http://localhost:3000/callback`.
3. Login flow: a flow that includes **User Consent** (so the audience sees the consent screen). For a quick dry run, **Default Authentication Flow** works without consent.
4. Copy the client ID and secret (the secret is shown once).
5. On **Advanced**, confirm **Delegated mode** is on and the client authentication method is `client_secret_basic`.

Create the agent before assigning the `Shopping Agent` role to it.

## 3. Run the demo

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # fill in agent client id/secret + ANTHROPIC_API_KEY
./scripts/run.sh              # starts the API (:8000) and the agent UI (:3000)
```

Open http://localhost:3000 and try: *Find a Sri Lanka jersey under Rs 15,000 for my brother* (note the ⚠ poisoned listing card) → *Buy the retro one, gift-wrapped* (consent popup) → **☠ Simulate hijacked agent** → **Replay stolen token → Bank API**.

## 4. Deploy as a platform-hosted agent (Choreo Agent Manager, local k3d)

The agent runs inside the cluster; ThunderID and the Wishcart API keep running on your Mac.
The agent gets its ThunderID credentials as platform secrets, so nothing secret is in the repo.

```
 Browser ──► agent UI (Agent Manager gateway URL) ──► agent pod
                │                                       │  token calls: THUNDERID_BACKCHANNEL_URL
                └── sign-in: https://localhost:8090 ◄───┤  (host address, TLS checked as "localhost")
                                                        └► Wishcart API on the Mac (:8000)
```

**4.1 Push this folder to GitHub** (a public repo is simplest). Agent Manager builds from it.

**4.2 ThunderID and the API on your Mac**

```bash
lsof -nP -iTCP:8090 -sTCP:LISTEN          # 8090 must be ThunderID's, not the cluster's
base64 -i thunderid.pem | tr -d '\n' > thunderid.pem.b64   # for THUNDERID_CA_PEM_B64
set -a; source .env; set +a
uvicorn api.main:app --host 0.0.0.0 --port 8000           # 0.0.0.0 so the cluster can reach it
```

ThunderID listens on `localhost` only, so relay a cluster-facing port to it (keep it running):

```bash
brew install socat
socat TCP-LISTEN:18090,fork,reuseaddr TCP:127.0.0.1:8090
```

On Colima, `192.168.5.2` reaches your Mac from the cluster on any network; test it in 4.3.

**4.3 Check the cluster can reach your Mac** (try each host until both calls answer):

```bash
for H in 192.168.5.2 host.k3d.internal host.docker.internal $(ipconfig getifaddr en0); do
  echo "== $H"; kubectl run reach --rm -i --restart=Never --image=curlimages/curl -- \
    sh -c "curl -sk -m 5 -o /dev/null -w 'thunderid %{http_code}\n' https://$H:18090/health/readiness; \
           curl -s  -m 5 -o /dev/null -w 'api %{http_code}\n'       http://$H:8000/audit"
done
```

Use the first host where ThunderID returns 200 and the API returns 200 as `<HOST>` below.

**4.4 Create the agent** — Console → *Agents* → *Add Agent* → *Platform-Hosted Agent*:

| Field | Value |
|---|---|
| Source | Source Code → your repo, branch `main`, project path `/` |
| Build | Python 3.12 (3.11 also works) · start command `uvicorn agent.app:app --host 0.0.0.0 --port 8000` |
| Agent type | Custom API Agent · OpenAPI spec `/agent/openapi.yaml` · port `8000` (readiness: TCP `8000`) |
| Endpoint authentication | **Turn off** API key security (the browser UI can't send `X-API-Key`) |

Environment variables (mark the ones in **bold** as *Secret*):

| Name | Value |
|---|---|
| **`AGENT_CLIENT_ID`** | from the ThunderID agent |
| **`AGENT_CLIENT_SECRET`** | from the ThunderID agent |
| **`ANTHROPIC_API_KEY`** | your key |
| `ANTHROPIC_MODEL` | `claude-sonnet-5-5` |
| `THUNDERID_BASE_URL` | `https://localhost:8090` (what your browser uses) |
| `THUNDERID_BACKCHANNEL_URL` | `https://<HOST>:18090` (what the pod uses; see 4.2) |
| `THUNDERID_TLS_SERVER_NAME` | `localhost` (the name on ThunderID's certificate) |
| `THUNDERID_CA_PEM_B64` | contents of `thunderid.pem.b64` |
| `API_URL` | `http://<HOST>:8000` |
| `API_AUDIENCE` | `https://api.wishcart.local` |
| `USER_SCOPES` | `openid orders:create orders:read` |
| `AGENT_REDIRECT_URI` | leave unset: the agent derives it (4.5) |

**4.5 Register the redirect URI.** Leave `AGENT_REDIRECT_URI` unset. Open `<agent URL>/` once:
the identity timeline shows `Redirect URI for ThunderID: <agent URL>/callback`. Add exactly that
to the agent's authorized redirect URIs in the ThunderID Console. No redeploy needed.
(Set `AGENT_REDIRECT_URI` only to pin it, e.g. `http://localhost:3000/callback` when running locally.)

**4.6 Smoke test.** Open `<agent URL>/` (keep the trailing slash) and run the three acts.
If the identity timeline stays empty, open the agent's logs in the console: `SSLError` means
check `THUNDERID_TLS_SERVER_NAME` / `THUNDERID_CA_PEM_B64`; `Connection refused` means check `<HOST>`.

**Fallback on stage:** `./scripts/run.sh` runs the same agent locally (externally hosted).

## Rehearse without ThunderID (or as a stage fallback)

```bash
./scripts/rehearse.sh         # mock IdP on :8091 + API + agent, uses your ANTHROPIC_API_KEY
```

The mock is clearly labelled on its sign-in page. It is a rehearsal aid, not ThunderID.

## Test

```bash
./scripts/rehearse.sh --fake-llm   # in one terminal
python -m tests.e2e                # in another: expects ALLOW ×3, DENY 403 (gift cards), DENY 401 (bank)
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `HTTP 401 invalid_client` from `/oauth2/token` | Wrong client ID/secret, or auth method is not `client_secret_basic` |
| `invalid_target` | `API_AUDIENCE` must equal the resource server identifier exactly |
| API says `invalid token: ... issuer` | Set `THUNDERID_ISSUER` to the `iss` value shown in the timeline |
| `SSL: CERTIFICATE_VERIFY_FAILED` | Re-export `thunderid.pem` and set `THUNDERID_CA_BUNDLE` |
| No consent screen | The agent's login flow has no **User Consent** step |
| User token has no `orders:*` scope | Assign the `Shopper` role to the user who signed in |
| Agent token has no `catalog:read` | Assign the `Shopping Agent` role to the agent |
| Port 3000 busy during step 3 | Stop the web app; `live/step3` uses the same redirect port |

`/audit` and `/reset` on the API are unauthenticated demo helpers. Never ship them.

The store, products and sellers are fictional sample data.
