# This fork: the Meteors tab

Upstream [Maselkov/gtnh-craft-monitor](https://github.com/Maselkov/gtnh-craft-monitor) plus a
**Meteors** tab for the Blood Magic meteor controller (`meteor.lua` from gtnh-meteor-oc, on its own
in-game computer). Everything else is upstream's.

## What it adds

- `server/gcm/meteor.py`, `server/gcm/routes/meteor.py`: `POST /api/meteor/report` (API key) takes
  the controller's report and answers with the site's config revision and queued commands;
  `GET /api/meteor` (viewers) and `PUT /api/meteor/config`, `POST /api/meteor/command` (operators).
- `server/static/js/meteor.js` + the tab in `index.html`: live state, LP, each type's stock and why
  it is or isn't summoning; operators edit types and settings, switch types on/off, "Summon next",
  pause/resume, clear stuck, and choose one export bus per type or one shared bus.
- MCP tools `meteors`, `meteor_command`, `meteor_update_type`.
- `server/dev.py` fakes a meteor computer too.

**Production rates** (`server/gcm/production.py`, `static/js/production.js`): how much of an item
came in (made) and went out (used) over 10m / 30m / 1h / 6h / day / week, per second, minute and
hour, from the item history GCM already records. It's in each item's dialog, and the Network tab's
**Production** button lists every item that moved. Operators can **Measure from now**: the item
joins the watched-items list, so network_browser.lua reads it every `WATCH_INTERVAL_SECONDS`
instead of only on full scans. Made and used are lower bounds (what's made and used between two
readings cancels out); net is exact. API: `GET /api/network/production`, `.../production/top`,
`POST /api/network/meters`, `.../meters/stop`; MCP tool `production`. network_browser.lua now sends
its watch interval with each check (optional: older copies still work).

The config is stored under one key in app.db's existing `settings` table: **no schema change**, so
the upstream image runs on the same `data/` directory (users, tokens and history untouched) and
rolling back is just switching the image back.

## Image

`.github/workflows/fork-image.yml` merges upstream `main` into this branch at build time, runs the
server and frontend tests, and pushes `ghcr.io/13011brett/gtnh-craft-monitor:meteors` (plus a
`meteors-<upstream>-<fork>` tag per build, for rollback). It runs on every push to `meteors`, daily
(skipped when neither side changed) and by hand. A merge conflict fails the run and leaves the
last image in place. Nothing is pushed back to the repository.

Deploy: in `docker-compose.override.yml` on the host,

```yaml
services:
  gtnh-craft-monitor:
    image: ghcr.io/13011brett/gtnh-craft-monitor:meteors
```

then `docker compose pull && docker compose up -d`. Back to upstream: remove that line and do the
same.
