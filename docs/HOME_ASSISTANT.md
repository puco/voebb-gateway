# Home Assistant

Three levels; start with 1.

## 1. RESTful sensors + rest_command (no custom code)

`deploy/homeassistant/voebb.yaml` is a ready-made package:

- `sensor.vobb_loans` (count, all loans as attributes), `sensor.vobb_next_due` (date),
  `sensor.vobb_days_until_due`, `sensor.vobb_ready_for_pickup`
- `sensor.vobb_wishlist_available`, `sensor.vobb_gateway_requests_today`,
  `binary_sensor.vobb_gateway_paused`
- `sensor.vobb_next_volumes_on_the_shelf` (followed series whose next volume is at your
  libraries, all series as attributes), `sensor.vobb_watched_games_on_the_shelf`
- `rest_command.voebb_renew_due` (`days`, `dry_run`), `rest_command.voebb_return_check` (`branch`)
- automations: forward gateway webhooks to each person's phone (map card/reader ids to notify
  actions in `phones:`; unmapped alerts go to `default`), with an "Open in VÖBB" button when the
  alert has a link and "Check again" when a return check still misses books; auto-renew 2 days
  before due

Setup: see the header of the YAML file. Entity ids are generated from the names - check them
in HA (the "Ö" becomes "o") and fix the automation's `entity_id`.

Sensors read the gateway cache, so HA's `scan_interval` costs voebb.de nothing.

**Several cards** (docs/MULTI_ACCOUNT.md): the package's routes (`/api/v1/account`, …) serve
the default card. For each further person copy the `rest:` block and point it at
`/api/v1/accounts/<name>/account` (and `/accounts/<name>/wishlist`, `/accounts/<name>/renew`),
renaming the sensors, e.g. `sensor.vobb_anna_loans`. `GET /api/v1/family/due?days=7` lists
everyone's loans due soon (each with `account` and `display_name`) for one family card.
`GET /api/v1/accounts` lists the configured names.

**Switch games on the shelf** (docs/GAMES.md): `GET /api/v1/games?available=true` returns
`count` and `games[]` (title, platform, `available_at`) from the games index – no VÖBB request:

```yaml
rest:
  - resource: http://voebb-gateway:8080/api/v1/games?available=true
    headers: { Authorization: !secret voebb_auth_header }
    scan_interval: 3600
    sensor:
      - name: "VÖBB Switch games available"
        value_template: "{{ value_json.count }}"
        json_attributes: [games, as_of]
```

**Gateway health**: `GET /api/v1/status` (no VÖBB request) also returns `uptime_seconds` and
`started_at` (since the gateway process started) and `latency_ms` – how fast voebb.de answers:
`median` and `p95` in milliseconds over the last answered requests (up to 200, kept in memory, so
`null` with `samples: 0` right after a restart):

```yaml
rest:
  - resource: http://voebb-gateway:8080/api/v1/status
    headers: { Authorization: !secret voebb_auth_header }
    scan_interval: 300
    sensor:
      - name: "VÖBB response time"
        value_template: "{{ value_json.latency_ms.median }}"
        unit_of_measurement: "ms"
        json_attributes_path: "$.latency_ms"
        json_attributes: [p95, samples]
      - name: "VÖBB gateway uptime"
        value_template: "{{ value_json.uptime_seconds }}"
        unit_of_measurement: "s"
        device_class: duration
```

### Followed series

Use the gateway bearer token and a reader id (see the MCP tool `list_accounts`). The unprefixed
routes below select the default reader, or the reader named by `?reader=<id>`.

| Method and path | Response or body |
|---|---|
| `GET /api/v1/readers/<reader>/followed-series` | `count`, `as_of` and `series[]` with `follow`, `next_volume`, `status` and `suggest_in_order`. It reads cached VÖBB availability. `?refresh=true` permits bounded live checks |
| `GET /api/v1/readers/<reader>/followed-series/<key>` | all known volumes with read, next, watched and after states, plus the pickup run and unnumbered volume keys. Uses the discovery lookups cap |
| `POST /api/v1/readers/<reader>/followed-series` | set `series` and optionally `language`, `in_order`, `watch_ahead`, `notify_shelf`, `notify_new`, `author` and `dnb_series_ids`. The body defaults to `"dry_run":true`. Send `"dry_run":false` to create the subscription or apply the supplied settings |
| `DELETE /api/v1/readers/<reader>/followed-series/<key>` | use the returned `follow.series_key`. The query defaults to `dry_run=true` and previews a removal. Send `?dry_run=false` to remove it |

Each route also accepts `/api/v1/followed-series` and, where applicable, `/<key>`. If there
is a next volume, `status` is its availability, such as `at_your_libraries` or `not_checked`.
Otherwise the status is `no_volumes`, `on_loan`, `no_numbered_unread` or `complete`.

### Games watch list

`GET /api/v1/games/watch?reader=<id>` returns `count`, `games` and `as_of` from the
cache. Each game includes `on_shelf`, `earliest_due_date`, `outside_copies` and
`checked_at`. Use the default cache-only read for sensors. To manage watches from an
explicit action, send `POST /api/v1/games/watch` with
`{"record_id":"…","reader":"…","notify":true,"dry_run":false}` or
`DELETE /api/v1/games/watch/{record_id}?reader=<id>&dry_run=false`.

### Return check

Start a return check after dropping off the bag with `POST /api/v1/visit/return-check`
and `{"branch":"…"}`. Read the job progress and most recent result with
`GET /api/v1/visit/return-check?branch=<branch>`. The GET is cache-only.
The scheduled follow-up sends `return_check_result` with outcome lists that HA can
use to send a household notification. See [PICKUP.md](PICKUP.md#visit-return-check).

### Gateway → HA alerts

Set `VOEBB_HA_WEBHOOK_URL=http://homeassistant:8123/api/webhook/voebb-gateway`. The gateway posts
`{"kind", "title", "message", ...}` with kinds below. Per-person alerts (`wishlist_available`,
`due_soon`, `new_releases`, `ordered`, `loans_returned`) also carry `account` and `display_name`,
so an automation can notify that person's phone; with several cards the title names the person.

| kind | when | extra fields |
|---|---|---|
| `wishlist_available` | a watched title became available (in your branches) | `item_id`, `branches`, `url` |
| `game_available` | a watched game became available on the shelf at a reader's preferred branch | `reader`, `account`, `display_name`, `item_id`, `title`, `branch`, `shelf_mark`, `url` |
| `due_soon` | after an account poll, loans due within `VOEBB_DUE_SOON_DAYS` | `loans[]` |
| `parse_error` | VÖBB page could not be parsed (site changed?) | – |
| `auth_error` | login rejected | – |
| `new_releases` | weekly: new titles by followed authors | `books[]` (title, isbn, in_voebb) |
| `series_next_available` | a watched volume is on the shelf at a reader's preferred library | `reader`, `account`, `display_name`, `series`, `series_key`, `sub_series`, `volume`, `volume_key`, `branch`, `shelf_mark`, `item_id`, `language` |
| `series_new_volume` | a new DNB volume enters the reader's watch window after the first scan | `reader`, `account`, `display_name`, `series`, `series_key`, `sub_series`, `volume`, `volume_key` |
| `ordered` | an order was placed | `item_id`, `fee` |
| `loans_returned` | a read of a card (poll, refresh, any live account read) finds loans gone since the last read: returned and registered by the library. Once per read, only when something went | `titles[]` |
| `return_check_result` | a scheduled follow-up verifies loans or finishes its attempts | `branch`, `job_id`, `initial_job_id`, `booked_late[]`, `still_missing[]`, `unverified[]`, `refresh_errors`, `refresh_warnings`, `recheck_at` |
| `canary_failed` | the daily page check (`VOEBB_CANARY_ENABLED`, docs/TRAFFIC_POLICY.md) could not parse VÖBB's pages | – (the error is the message) |

For both series alerts, `title` is the volume title, `account` is the reader id, and
`volume` is the catalogue volume number or `null` for an unnumbered volume.

### Barcode scan → "is it in the library?"

Scan an ISBN with the HA companion app (or any scanner that can call a URL) and call
`GET /api/v1/lookup?isbn=<isbn>` from a script/automation; reply with a notification built from
`voebb.in_catalogue`, `voebb.available_now` and `voebb.matches[0].title`.

## 2. Assist / voice via the MCP Client integration

HA's *Model Context Protocol Client* integration lets HA's conversation agent use our tools
("Which library books are due this week?"). URL: `http://voebb-gateway:8080/mcp`.

**Open question (ROADMAP M3):** verify whether HA's MCP client can send a static
`Authorization` header. If it only supports OAuth, either add OAuth to the gateway (M5) or run
a second, LAN-only listener without auth bound to the HA network - never expose that one
through the tunnel.

## 3. Native integration / add-on (later)

- `src/voebb` has no gateway dependencies, so a custom integration could talk to the gateway
  REST API (preferred: one throttle, one budget) and expose proper entities, a calendar and
  services. Do **not** run a second scraper inside HA next to the gateway.
- HA OS users: package the image as an add-on (`config.yaml` + the existing Dockerfile).
