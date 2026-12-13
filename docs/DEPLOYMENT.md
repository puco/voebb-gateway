# Deployment

Written for whoever deploys this - a person or an infrastructure agent. Section 1 is the
contract (what the service needs and guarantees); section 2 is a step-by-step runbook.

## 1. Deployment contract

| Item | Value |
|---|---|
| Image | `ghcr.io/puco/voebb-gateway:latest` (public, linux/amd64) = the newest **release**. A release tag `vX.Y.Z` publishes `:X.Y.Z`, `:X.Y` and `:latest`; every push to `main` publishes only `:main` and `:sha-<short commit>` (for trying things out). What changed: [CHANGELOG.md](../CHANGELOG.md); how to release: [RELEASING.md](RELEASING.md). |
| Process | one ASGI server (uvicorn) as uid **10001**, non-root, `python -m gateway` |
| Port | **8080/tcp** HTTP (change with `VOEBB_PORT`). No TLS inside - terminate TLS in the tunnel / reverse proxy. |
| Health | `GET /healthz` → 200 `{"ok":true,...}`, no auth. Built-in Docker `HEALTHCHECK` every 60 s. |
| Version | `GET /version` → `{"version","commit","built","url"}`, no auth (CI bakes the commit into the image). Also in `/healthz` (`commit`) and on the web app's Status page. |
| State | volume **`/data`** (SQLite `gateway.sqlite3` + WAL files, `throttle.json`, `covers/` image cache, `mcp-oauth/` encrypted OAuth state when MCP OAuth is on - a few MB). Must be writable by uid 10001. Back it up. |
| Replicas | **exactly 1.** Never scale out or run blue/green side by side: the request budget towards voebb.de and the SQLite file are per instance - two instances double the traffic to the library and race on the database. |
| Resources | ~115 MiB RAM idle, negligible CPU. 256 MiB limit is plenty. |
| Shutdown | SIGTERM → graceful stop in < 1 s. |
| Restarts | safe at any time (cache, wishlist and budget state are on `/data`). |
| Config | environment variables only (`env_file`), see §3. Secrets: VÖBB card passwords, `VOEBB_API_TOKEN`, OIDC client secrets, web session secret, MCP OAuth signing key. |
| Outbound | HTTPS to `www.voebb.de` (rate-limited by the app itself), `services.dnb.de`, `portal.dnb.de` (covers), `openlibrary.org`, `covers.openlibrary.org`, `nominatim.openstreetmap.org` (once, only with `VOEBB_HOME_ADDRESS`), optionally `www.googleapis.com`, the Pocket ID issuer URL (must be reachable **from the container**), and the HA webhook / ntfy URL if set. |
| Inbound | one public HTTPS hostname (Cloudflare Tunnel or reverse proxy) → `http://<container>:8080`. Paths: `/mcp` (Claude, bearer token or OAuth), `/api/v1/*` (Home Assistant, bearer token), `/web/*` (browser, Pocket ID login), `/` (redirect), `/healthz`, `/version`. With MCP OAuth also `/.well-known/oauth-*`, `/register`, `/authorize`, `/token`, `/revoke`, `/consent`, `/auth/callback` (§6). |
| Auth in front | **No** interactive SSO (e.g. Cloudflare Access) in front of `/mcp` or `/api` - Claude's servers and HA cannot complete it; the bearer token (or the gateway's own OAuth, §6) is the gate there. `/web` has its own OIDC login. |
| Clock / TZ | none needed; schedules use Europe/Berlin internally. |

## 2. Runbook (homelab, Docker Compose)

```bash
mkdir -p /srv/voebb-gateway && cd /srv/voebb-gateway
curl -fsSLO https://raw.githubusercontent.com/puco/voebb-gateway/main/compose.yaml
curl -fsSL  https://raw.githubusercontent.com/puco/voebb-gateway/main/.env.example -o .env
chmod 600 .env                      # then fill it in (§3)
mkdir -p data && sudo chown 10001 data
docker compose pull && docker compose up -d                       # LAN only
docker compose --profile tunnel up -d                             # + Cloudflare Tunnel
```

Verify (all must pass):

```bash
curl -fsS localhost:8080/healthz                                          # {"ok":true,...}
curl -fsS localhost:8080/version                                          # which commit runs
curl -fsS -H "Authorization: Bearer $VOEBB_API_TOKEN" localhost:8080/api/v1/accounts
curl -s -o /dev/null -w '%{http_code}\n' localhost:8080/api/v1/status     # 401 without token
curl -s -o /dev/null -w '%{http_code}\n' https://voebb.<domain>/web/      # 303 -> login (web on)
docker inspect --format '{{.State.Health.Status}}' voebb-gateway            # healthy
docker logs voebb-gateway | grep 'voebb-gateway up'   # lists accounts, public hosts, web URL
```

`/api/v1/accounts` must list every configured card with `"card_configured": true`. It makes
no request to the library; the first live login happens on the first account read or poll.

**Upgrade:** `docker compose pull && docker compose up -d` (stop-then-start; never run the old
and new container at the same time). Read the [CHANGELOG](../CHANGELOG.md) first. **Rollback:** set `image:` to the previous release, e.g. `:0.1.0` (or a `:sha-<commit>` tag).

**Backup:** copy `data/` while the container is stopped, or online with
`sqlite3 data/gateway.sqlite3 ".backup data/backup.sqlite3"`. Losing it only loses wishlists,
reading history and followed authors - library data is re-read from VÖBB.

## 3. Configuration (`.env`)

Annotated template: [`.env.example`](../.env.example). The gateway validates the config at
startup and exits with a clear message (never echoing secrets) when something is missing.

| Variable | Required | Notes |
|---|---|---|
| `VOEBB_API_TOKEN` | yes | ≥ 32 chars, `openssl rand -hex 32`. Bearer token for `/mcp` and `/api`. |
| `VOEBB_ACCOUNTS` + `VOEBB_ACCOUNT_<NAME>_CARD` / `_PASSWORD` | yes (or the single-card pair below) | names `a-z0-9_-`, first = default card. Optional per card: `_DISPLAY_NAME`, `_PREFERRED_BRANCHES`, `_ALLOW_ORDER`, `_ALLOW_RENEW`. See [MULTI_ACCOUNT.md](MULTI_ACCOUNT.md). |
| `VOEBB_CARD_NUMBER`, `VOEBB_PASSWORD` | alternative | single card, account name `default` |
| `VOEBB_PUBLIC_HOSTS` | for Claude | public hostname(s), comma separated; otherwise `/mcp` answers 421 |
| `VOEBB_CONTACT` | recommended | URL or e-mail put into the User-Agent sent to voebb.de |
| `VOEBB_PREFERRED_BRANCHES` | recommended | quoted, comma separated, as VÖBB spells them |
| `VOEBB_OIDC_ISSUER`, `VOEBB_OIDC_CLIENT_ID`, `VOEBB_OIDC_CLIENT_SECRET`, `VOEBB_OIDC_ALLOWED_GROUP` | for the web app | Pocket ID; see [WEB.md](WEB.md). Web app is off when issuer/client id are unset. |
| `VOEBB_WEB_NO_LOGIN` | optional | `true` = no login for requests to a LAN-only `VOEBB_WEB_PUBLIC_URL` (e.g. `http://voebb.lan:8080`); refused for public URLs. See [WEB.md](WEB.md). |
| `VOEBB_WEB_PUBLIC_URL`, `VOEBB_WEB_SESSION_SECRET` | with OIDC or no-login | `https://voebb.<domain>`; secret ≥ 32 chars |
| `VOEBB_MCP_OIDC_CLIENT_ID`, `VOEBB_MCP_OIDC_CLIENT_SECRET` | for Claude OAuth | a **second** Pocket ID client for `/mcp` (§6). MCP OAuth is on when the client id is set; also needs `VOEBB_OIDC_ISSUER` and uses `VOEBB_OIDC_ALLOWED_GROUP`. |
| `VOEBB_MCP_OAUTH_SIGNING_KEY` | optional | ≥ 32 chars; signs the gateway's MCP tokens and encrypts `data/mcp-oauth/`. Default: the MCP client secret (required if the client is public). Changing it disconnects Claude (reconnect once). |
| `VOEBB_PUBLIC_URL` | optional | public base URL (OAuth issuer, `/mcp` resource URL); default `VOEBB_WEB_PUBLIC_URL` |
| `CLOUDFLARE_TUNNEL_TOKEN` | with `--profile tunnel` | |
| `VOEBB_HA_WEBHOOK_URL`, `VOEBB_NTFY_URL` | optional | notifications |
| `VOEBB_POLLER_ENABLED` | default `true` | background account polls (07:40/18:20, staggered per card) and wishlist checks |
| `VOEBB_DAILY_BUDGET` | default 300 | max requests/day to voebb.de for the whole household |
| `VOEBB_COVERS_VOEBB_DAILY_REQUESTS` | default 20 | loan covers: VÖBB requests/day for exact-edition matching, see [COVERS.md](COVERS.md) |
| `VOEBB_IGDB_CLIENT_ID`, `VOEBB_IGDB_CLIENT_SECRET` | optional | console game covers from IGDB (a free Twitch app, setup in [COVERS.md](COVERS.md) "Game covers"). Unset = games keep their platform tiles. |
| `VOEBB_ALLOW_ORDER` | default `false` | orders cost money; keep off (ordering is not implemented yet) |

## 4. Public access

Claude's custom connectors call the server **from Anthropic's cloud**, so `/mcp` needs a public
HTTPS hostname. A Tailscale-only address works for your own devices and HA, not for Claude.

**Cloudflare Tunnel (recommended, no open ports):** Zero Trust → Networks → Tunnels → create →
token into `CLOUDFLARE_TUNNEL_TOKEN`; public hostname `voebb.<domain>` → service
`http://voebb-gateway:8080`; `VOEBB_PUBLIC_HOSTS=voebb.<domain>`;
`docker compose --profile tunnel up -d`. Optionally a WAF rate-limit rule.

**Existing reverse proxy (Traefik/Caddy/NPM):** route the hostname to port 8080 on the
container's network, keep `Host` unchanged, allow request bodies of a few KB and streaming
responses (MCP uses Server-Sent Events) - no response buffering on `/mcp`.

**Phones:** the web app can be installed to the home screen and works offline with the pages
seen before (docs/WEB.md "App on the home screen and offline"). Browsers allow that only over
**HTTPS** - open it via the public hostname or another TLS proxy, not `http://<lan-ip>:8080`.

## 5. Pocket ID (web app)

Create an OIDC client with callback `https://voebb.<domain>/web/auth/callback`, PKCE on, and a
group `voebb` with the household members. Details and security notes: [WEB.md](WEB.md).

## 6. Connect Claude

Two ways in; both can be used at the same time.

**Static token** (Claude Code, scripts, clients that can send a header):
`claude mcp add --transport http voebb https://voebb.<domain>/mcp --header "Authorization: Bearer <token>"`.

**OAuth with Pocket ID** (claude.ai / Claude apps custom connector - they cannot send a fixed
header). The gateway runs FastMCP's OIDC proxy: towards Claude it is an OAuth authorization
server with dynamic client registration and PKCE (`/.well-known/oauth-protected-resource/mcp`,
`/.well-known/oauth-authorization-server`, `/register`, `/authorize`, `/token`), and it hands the
actual login to Pocket ID through one fixed client. Same rule as the web app: the Pocket ID
`groups` claim must contain `VOEBB_OIDC_ALLOWED_GROUP` - checked when the token is issued and
again on every `/mcp` request (signed ID token, re-validated against Pocket ID's keys).

1. Pocket ID → OIDC Clients → **Add**: name `voebb-gateway MCP`, callback URL
   **`https://voebb.<domain>/auth/callback`** (exactly that - not the web app's
   `/web/auth/callback`), PKCE on, not a public client (so it gets a secret). Optionally
   restrict "Allowed user groups" to `voebb` as a second fence. Keep the web app's client separate.
2. `.env`:
   ```
   VOEBB_OIDC_ISSUER=https://id.<domain>          # already set for the web app
   VOEBB_OIDC_ALLOWED_GROUP=voebb
   VOEBB_MCP_OIDC_CLIENT_ID=<client id from step 1>
   VOEBB_MCP_OIDC_CLIENT_SECRET=<client secret from step 1>
   VOEBB_PUBLIC_URL=https://voebb.<domain>         # or rely on VOEBB_WEB_PUBLIC_URL
   VOEBB_PUBLIC_HOSTS=voebb.<domain>
   ```
   Restart. Check: `curl -s https://voebb.<domain>/.well-known/oauth-authorization-server`
   lists `registration_endpoint`, and `curl -si -X POST https://voebb.<domain>/mcp` answers 401
   with `WWW-Authenticate: Bearer ... resource_metadata="https://voebb.<domain>/.well-known/oauth-protected-resource/mcp"`.
3. Claude → Settings → Connectors → **Add custom connector**: URL `https://voebb.<domain>/mcp`,
   leave the OAuth client id/secret fields empty (Claude registers itself) → **Connect**.
   The browser shows the gateway's consent page, then the Pocket ID login, then returns to Claude.
   Each household member connects with their own Pocket ID account.

The proxy keeps client registrations and the (encrypted) Pocket ID tokens in `data/mcp-oauth/`,
so connectors survive restarts and upgrades. Removing someone from the group cuts them off at
their next request; deleting `data/mcp-oauth/` (or changing the signing key) disconnects everyone.
Note: every MCP OAuth user can use all configured library cards - same as the token.

**ChatGPT** (not tested yet) connects the same way as claude.ai: OAuth with dynamic client
registration, no fixed header, so steps 1-2 above are all the gateway needs (it does not
restrict which redirect URLs a client registers). In ChatGPT, add a custom MCP server with URL
`https://voebb.<domain>/mcp` and authentication **OAuth**, client id/secret empty. Where that
lives has moved between ChatGPT versions (Settings → Connectors → Advanced → Developer mode in
older guides, the Plugins page in newer ones), and which plans may call write tools differs:
on a read-only plan, reading loans, search, the wishlist and history still works; renewals,
wishlist changes and read marks do not. If the login stops halfway, `docker logs voebb-gateway`
shows at which step.

## 7. Security checklist

- [ ] `.env` mode 600, never committed; token ≥ 32 random chars, rotate if leaked (restart).
- [ ] Port 8080 published on `127.0.0.1` or the internal docker network only; public traffic via tunnel/proxy.
- [ ] No SSO gate in front of `/mcp` and `/api`; `/web` and MCP OAuth protected by Pocket ID group `voebb`.
- [ ] `VOEBB_ALLOW_ORDER=false`; `data/` backed up.
- [ ] Anyone with URL + token can act on all configured library cards - treat it like the cards.

## 8. Cloud instead of homelab

Works the same on any small VM. Downsides: a datacenter IP (VÖBB may treat it differently -
unverified), credentials leave your network, one more machine to patch.

### Distances to the branches

| Variable | Default | Meaning |
|---|---|---|
| `VOEBB_HOME_ADDRESS` | - | Home address; geocoded once via OpenStreetMap Nominatim, cached for a year |
| `VOEBB_HOME_COORDS` | - | `lat,lon` instead - no lookup at all, wins over the address |
