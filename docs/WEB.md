# Web app (household dashboard)

`https://<your-host>/web/` - loans of every card with cover thumbnails ([COVERS.md](COVERS.md)), renewals (check first, then confirm),
catalogue search with per-branch availability and pickup plan, **Discover** (book search in
DNB / Open Library with a per-book "Check VÖBB", similar books, followed authors), wishlists,
gateway status.
Server-rendered (Jinja2, no JavaScript build), served by the same container as `/mcp` and
`/api`. Code: `src/gateway/web.py`, templates in `src/gateway/templates/`.

## Login: OIDC with Pocket ID

Claude (MCP) and Home Assistant (REST) keep using the bearer token; only `/web/...` uses
OIDC + a session cookie. Anyone in the allowed group sees and manages **all** cards
(household model, like the shared token).

### In Pocket ID

1. *OIDC Clients → Add*: name `VÖBB`, callback URL `https://<your-host>/web/auth/callback`,
   PKCE on. Confidential client (keep the secret) or public client (no secret, PKCE only).
2. *User Groups*: create `voebb`, add the family members. Optionally restrict the client to
   that group too (*Allowed user groups*) - the gateway checks the `groups` claim anyway.

### In the gateway's `.env`

```env
VOEBB_OIDC_ISSUER=https://id.example.org        # Pocket ID's APP_URL
VOEBB_OIDC_CLIENT_ID=...
VOEBB_OIDC_CLIENT_SECRET=...                    # empty for a public client
VOEBB_OIDC_ALLOWED_GROUP=voebb                  # "" = anyone who can log in
VOEBB_WEB_PUBLIC_URL=https://voebb.example.org  # builds the callback URL
VOEBB_WEB_SESSION_SECRET=...                    # openssl rand -hex 32
VOEBB_WEB_SESSION_HOURS=168
```

The web app is on when issuer + client id are set; the gateway refuses to start if the public
URL or a session secret (>= 32 chars) is missing. The container must reach the issuer URL
itself (discovery, token exchange) - not only the browser.

## Security

- Authorization code flow + PKCE (S256), state and nonce checked by Authlib.
- Session: signed cookie `voebb_web`, path `/web`, HttpOnly, SameSite=Lax, Secure on https,
  expires after `VOEBB_WEB_SESSION_HOURS`. Holds name, email, groups and a CSRF token -
  no OIDC tokens, no VÖBB data. The session is renewed on login (no fixation).
- Every POST carries the CSRF token. `next=` after login only accepts local `/web` paths.
- A web session never opens `/api` or `/mcp` - those stay bearer-only.
- Writes keep the safety rules: renewals are checked with VÖBB first and confirmed per loan;
  `VOEBB_ALLOW_RENEW` (per card) is respected; ordering is not offered yet (ROADMAP M4).
- Logging out clears the gateway session; the Pocket ID session stays (single sign-on).

## Traffic

Discover searches cost no VÖBB requests (metadata providers, cached 30 days). Opening a book
("Check VÖBB") is one catalogue search (3 requests, cached 1 h); no VÖBB checks happen
automatically while browsing results.

Pages read through the same cache as MCP/REST. Opening the overview with expired caches
logs in to each card (9 requests per card); "Refresh" forces one live read per card, at most
every 2 minutes.
