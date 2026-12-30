# Fuel Stats for Home Assistant

Send EV charging sessions from Home Assistant to a self-hosted
[fuel-stats](https://github.com/GasparMDQ/fuel-stats) web app. The web app prices each session from
your energy plan's tariff periods.

## Features

- **Any fuel-stats instance:** configure the URL of your own server.
- **Charging profiles:** add only the car + energy plan combinations you need. Each one becomes a device.
- **No duplicates:**
  - sending the same session again updates the existing entry;
  - an incomplete entry typed into the web app for the same car and day is completed instead of
    duplicated.
- **Nothing gets lost:** if the web app is unreachable, sessions are queued and retried, also after a
  restart.
- **Events for your automations:** `fuel_stats_session_synced` when a session is stored, and
  `fuel_stats_sync_problem` when one is rejected or still unsynced after one hour.

## Installation

### Marketplace (custom repository)

1. Settings → Marketplace → ⋮ → *Custom repositories* → add this repository as an *Integration*.
2. Install **Fuel Stats** and restart Home Assistant.

### Manual

Copy `custom_components/fuel_stats` into your Home Assistant `config/custom_components/` folder and
restart.

## Configuration

1. In the web app, open your profile page → **API tokens** and create a token (fuel-stats v0.3.0 or
   later). Pick an expiry (`30d`, `90d`, `1y` or `never`) and copy the value (`fst_...`); it is shown
   only once.
2. *Settings → Devices & services → Add integration → Fuel Stats*.
3. Enter the web app URL (e.g. `https://fuel.example.com`) and the API token.
4. On the integration page, choose **Add charging profile**. Pick an electric car and an energy plan;
   the car's default plan is preselected. Optionally set a name and a default location (default
   `Home`).

The integration stores only the URL and the API token; it never sees your password. If the token is
revoked or expires, Home Assistant asks for a new one (*Repairs* / the integration page); sessions
recorded in the meantime are queued and sent once the new token is in. To move to another URL or
token, use **Reconfigure** on the integration.

Upgrading from a version that used email and password: the stored password is removed on the first
start and Home Assistant asks for an API token. Profiles, devices and entities are kept.

## Entities (per profile)

| Entity | Description |
|---|---|
| Last odometer | Highest odometer recorded for the car (km) |
| Off-peak start / end | Off-peak window of the profile's energy plan (`HH:MM`), if it has one |
| Pending sessions | Sessions queued or rejected, not yet stored in the web app (diagnostic) |
| Last sync | When a session was last stored (diagnostic) |

## Actions

### `fuel_stats.create_charge_session`

```yaml
action: fuel_stats.create_charge_session
data:
  profile: <profile device id>
  session_id: "ev-1794823200"        # unique per charging session, chosen by you
  charge_start: "2026-11-17 23:02:00"
  charge_end: "2026-11-18 05:41:00"
  kwh: 28.4
  odometer: 45300
  location: Home                       # optional, overrides the profile default
response_variable: result              # {entry_id, operation: created|updated|completed_manual|queued, warning?}
```

Each session is sent as a home-charging entry priced by the profile's energy plan. Times are sent in
Home Assistant's local time zone.

### `fuel_stats.update_charge_session`

Correct a session that was already sent (or is still queued), e.g. a mistyped odometer:

```yaml
action: fuel_stats.update_charge_session
data:
  session_id: "ev-1794823200"
  odometer: 45310
```

### `fuel_stats.get_last_odometer`

Reads the car's highest recorded odometer straight from the web app, e.g. to validate a reading
before sending it:

```yaml
action: fuel_stats.get_last_odometer
data:
  profile: <profile device id>
response_variable: last               # {odometer, car_id}
```

## Development

All tooling runs in Docker:

```sh
docker compose run --rm tests                 # run the test suite
docker compose run --rm tests sh -c "pip install -q ruff && ruff check . && ruff format --check ."
```

## License

[MIT](LICENSE)
