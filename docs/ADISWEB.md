# aDIS/BMS protocol notes (voebb.de)

What we know about the web app behind voebb.de, collected from voebb-sync (MIT),
home-assistant-voebb (Apache-2.0) and the fixtures. **Verify against live pages** with
`scripts/trace.py` whenever something breaks - dates in brackets say when a fact was last seen.

## Basics

- Software: aDIS/BMS by a|S|tec (footer "Barrierefreie Bibliothekssoftware der |a|S|tec|",
  assets under `/aDISWeb_vob/`, `/aDISWeb_kopac86/`).
- No API, no SRU/Z39.50/OpenSearch advertised. `robots.txt` disallows `/aDISWeb/_*`.
- Server-side state machine (Tapestry-style). URLs carry no meaning except permalinks.

## URLs

| Purpose | URL |
|---|---|
| Start page (new session) | `GET https://www.voebb.de/aDISWeb/app/prod00` |
| Form posts | the current form's `action`, e.g. `/aDISWeb/_<sid>/app` (rotates!) |
| Item permalink | `https://www.voebb.de/aDISWeb/app/prod00?sp=SPROD00&sp=S<itemid>` e.g. `…&sp=SAK03318824` |
| Cover image | `https://www.voebb.de/vlb/cover/<ISBN>/s` (from `data-src` in result lists) |
| Login (OIDC) | `*SBK` redirects to `/oidcp/authorize…`; form posts to `logincheck` (relative) |

## The form protocol

Every page has `<form name="Form0">` with hidden fields:

```
identity  keyCode  focus  stz  source  selected  requestCount  scriptEnabled  scrollPos
```

- `_sid` (in the action path), `identity`, `requestCount` **rotate on every response** →
  re-read the form after every request (`AdisSession._absorb`).
- `scriptEnabled` is set to `true` by the site's JS before submit; we do the same.
- **Navigation links** (`htmlOnLink("*SBK")` in JS): post the whole form plus
  `keyCode=0` and `selected = "ZTEXT".ljust(12) + code`.
- **Script buttons** (`mjsOnScriptButtonClicked(…, '<field>')`): post `<field>=pressed`.
- **Submit buttons**: post `name=value` (or `name=pressed` + `source=$B` + `focus=<data-fld>`
  for table actions, see renew).
- Cookies: `_sid` cookie is path-scoped to `/aDISWeb/_<sid>`; let the cookie jar handle it.
- **Expiry**: no error - the server serves the start page again.

## Screen codes

| Code | Screen |
|---|---|
| `*SBK` | Mein Konto (→ login form when logged out; → Übersicht when logged in) |
| `*SZA` | Mein Konto – Ausleihen (only reachable from the account screens) |

Identify the current screen by `<h1>Aktuelle Seite: …</h1>` (`Page.screen_name`), e.g.
`Willkommen beim VÖBB`, `Anmeldung`, `Mein Konto - Übersicht`, `Mein Konto - Ausleihen`.
The `<title>` no longer repeats the screen name on all pages [2026-09].

## Flows (with request cost)

### Search (no login) – 2 requests (+1 with format filter)
1. `GET start` (or reuse a page that has the `$Autosuggest` field).
2. `POST {"$Autosuggest": query, "$Button": "Suchen"}` → result list `li.rList_li`.
3. Optional format filter: tick facet boxes in the "Medienart" branch → post
   `$CbTree_text=<sub-id>` (repeated) + the `Filtern` button's positional `$Button$n` name.
Only the first result page is rendered without JS (no pagination).

Result list selectors: `li.rList_li[data-ajax=<itemid>]`, `.rList_num`, `.rList_titel a[href]`
(permalink), `.rList_name` (2nd is author line), `.rList_jahr`,
`.rList_medium img[alt]`, `.rList_availability img[alt]` ("Verfügbar", "siehe Vollanzeige", …),
`.rList_cover img[data-src]`.

### Login – ~4 requests
1. `GET start` 2. navigate `*SBK` → 302 to OIDC login page (fields `L#AUSW`, `LPASSW`)
3. `POST logincheck` with `L#AUSW=<card>`, `LPASSW=<pw>`, `LLOGIN=Anmelden` → redirect to
   the account overview. Failure = login form again (+ `.fehler`/`[role=alert]` text).
Logged in ⇔ `input[name=SUO1_AUTHFU_1][value=Abmelden]` or a "Sitzung beenden" link.
**Never retry a failed login automatically.**

### Account overview (`Mein Konto - Übersicht`)
- `<dl>`: `Ausweis gültig bis`, `Abholcode`, `Kontostand vom:`.
- Counters as link text: `5 Ausleihen`, `Keine Vormerkungen`, `… Bereitstellung`, `… Bestellung`.
- Other links seen: `Gebührenkonto`, `E-Mail / SMS`, `Passwort`, `Adresse`, `Ausgabeort`.

### Loans (`Mein Konto - Ausleihen`) – `table#resptable-1`
Headers [2026-09]: `Markieren | Fällig am | Bibliothek | Titel | Hinweis`.
Titel cell lines (split on `<br>`): optional `[Medienart]`, `Title / Author`, shelf mark,
barcode (digits). `¬` marks sort-ignored articles. Hinweis: `1 Verlängerung`,
`Heute verlängert`, `nicht verlängerbar : …`. Row checkbox: `$RTable_checkbox[]`, value
`CheckCell`, `CheckCell_0`, … Empty account: prose "Keine Ausleihen" or one blank row [2026-09].

### Renew / check renewability – 1 request on the loans page
Buttons (each appears twice, top and bottom): `Alle verlängern`, `Markierte Medien verlängern`,
`Markierte Medien verlängerbar?`, `Zur Übersicht`. Post the form plus:
```
$RTable_checkbox[]=<row checkbox value>   (repeated, one per item)
<button name>=pressed      source=$B      focus=<button data-fld>
```
Result: the loans page again; success = due date moved (renew) / no blocking note (check).

### Order / reserve ("Bestellen/Vormerken") – 8 requests to the form [2026-12-12]
1. `GET` the item permalink (+ redirect). Every item page has one submit
   `Bestellen/Vormerken` (`$Button$1`, section "Weg zum Medium") - per title, not per copy.
2. Click it → 302 to `/oidcp/authorize?…&prompt=login`: VÖBB **always asks for the password
   again**, even in a logged-in session. Login as above (`idempotent=False`).
3. The callback lands on screen **`Bestellvorgang`** (`<h2>Titel: …</h2>`, the reader's name,
   VÖBB's explanation, then the form). Controls, found by their `<label>`:

| Label | Control | Notes |
|---|---|---|
| `Ausgabeort` | `<select>` (`$Select`) | empty default; `Lieferung nach Hause`, then every branch. ZLB: `ZLB: Amerika-Gedenkbibliothek (AGB)`, `ZLB: Berlin-Sammlungen`, `ZLB: Berliner Stadtbibliothek  (BStB)` - **no KiJuBi entry** |
| `Benachrichtigung bei Bereitstellung` | `<select>` (`$Select$0`) | `Ja` preselected |
| `Expressbestellung` | checkbox (`$Checkbox`) | copy from another library if the pickup library's is lent - **transport fees** |
| `Auch Lesesaalbestellung` | checkbox (`$Checkbox$0`) | |

   Buttons: `Weiter` (`$Button`), `Zurück` (`$Button$0`). **The form shows no fee.** VÖBB's
   text: pick a pickup place that owns a copy and leave "Expressbestellung" off to avoid
   transport; a pickup place without a copy always triggers a paid transport.
4. `Weiter` → **not captured yet** (we stopped before it, it may place the order). Whether a
   further confirmation step follows is unknown; `VoebbClient.order(confirm=True)` clicks
   `Weiter` once and stops (AdisError) if the screen is still `Bestellvorgang`.

Account overview counters (list items, e.g. `Keine Bestellungen (Magazin)`,
`Keine Bereitstellungen`, `Keine Vormerkungen`) are links when non-zero; their list pages
are not captured yet (both test cards had none).

### Logout
Click the "Sitzung beenden" link (best effort).

## Unknown / to verify (feed findings back here)

- Item detail page ("Vollanzeige") structure and holdings table → **ROADMAP M1**.
- What `Weiter` on `Bestellvorgang` shows (result or a confirmation step), and the
  `Vormerkungen` / `Bestellungen (Magazin)` / `Bereitstellungen` list pages - capture with the
  first real (free) Magazin order. Fees (`Gebührenkonto`).
- Is there an account wishlist ("Merkliste") we could sync?
- Session idle timeout length (tune `VOEBB_SESSION_REUSE_SECONDS`).
- Whether a non-browser User-Agent is accepted long-term.
- Whether datacenter IPs are treated differently from residential ones.
