# Deployment

## Homelab with Docker Compose (recommended)

```bash
git clone https://github.com/YOUR_GH_USER/voebb-gateway && cd voebb-gateway
cp .env.example .env          # fill in card number, password, token, hostnames
openssl rand -hex 32          # -> VOEBB_API_TOKEN
mkdir -p data && sudo chown 10001 data   # container runs as uid 10001
docker compose up -d --build
curl -s localhost:8080/healthz
curl -s -H "Authorization: Bearer $TOKEN" localhost:8080/api/v1/status
```

Runs on amd64 and arm64 (Pi 4/5, HA Green-class boxes, NAS, Proxmox LXC/VM).

## Reaching it from anywhere

Claude's custom connectors call your server **from Anthropic's cloud**, so `/mcp` must be
reachable over public HTTPS. A Tailscale-only address works for your own devices and HA, not
for Claude.

### Option A – Cloudflare Tunnel (no open ports)

1. Cloudflare Zero Trust → Networks → Tunnels → create tunnel → copy the token into
   `CLOUDFLARE_TUNNEL_TOKEN`.
2. Public hostname `voebb.<your-domain>` → service `http://voebb-gateway:8080`.
3. `VOEBB_PUBLIC_HOSTS=voebb.<your-domain>` (otherwise MCP answers 421).
4. `docker compose --profile tunnel up -d`.
5. Do **not** put Cloudflare Access' interactive login in front of `/mcp` - Claude's servers
   can't complete it. The bearer token is the gate. Optionally add a WAF rate-limit rule.

### Option B – Tailscale Funnel / reverse proxy

`tailscale funnel 8080` or Caddy/Traefik with a certificate. Same `VOEBB_PUBLIC_HOSTS` rule.

## Connect Claude

Claude → Settings/Customize → Connectors → **Add custom connector**:

- URL: `https://voebb.<your-domain>/mcp`
- Authentication: the request-header option, header `Authorization`, value `Bearer <token>`
  (Claude supports static credentials in request headers for remote MCP servers).

Test first with MCP Inspector (`npx @modelcontextprotocol/inspector`) or Claude Code:
`claude mcp add --transport http voebb https://voebb.<domain>/mcp --header "Authorization: Bearer <token>"`.

## Security checklist

- [ ] Token ≥ 32 random chars; rotate if leaked (restart container).
- [ ] `.env` readable only by you; never committed.
- [ ] Port 8080 bound to `127.0.0.1` or the docker network only; public traffic only via tunnel.
- [ ] `VOEBB_ALLOW_ORDER=false` unless you need it; keep `VOEBB_MAX_ORDER_FEE` low.
- [ ] Back up `data/` (wishlist, events, throttle state).
- [ ] Anyone with URL + token can act on your library account - treat it like your card.

## Upgrade path: OAuth

When more people (family) use it, replace the static token with OAuth: FastMCP ships auth
providers (e.g. GitHub/Google OAuth proxy) that also cover Claude's connector flow. Map each
OAuth identity to its own VÖBB credentials (multi-account, ROADMAP M5).

## Cloud instead of homelab

Works the same (any small VM). Downsides: datacenter IP (may be treated differently by
VÖBB - unverified), credentials leave your network, one more machine to patch.
