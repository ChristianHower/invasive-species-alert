# Invasive Species Early Warning

A lightweight, **set-it-and-forget-it** early-warning service for invasive
species. It polls the public [iNaturalist API](https://api.inaturalist.org/v1/docs/)
for new observations of configured invasive taxa inside a geographic bounding
box and **pushes** alerts — first to a bare-bones live web page, and optionally
by email.

No API keys, no data-access requests. All data comes from open endpoints.

## How it works

```
iNaturalist API  ──poll──►  background poller  ──┬─ new sighting ─► activity feed (page)
                                                 └─ CLUSTER forms ─► ALERT ─► page + email
```

- The **poller** runs inside the web server process on a timer.
- Each poll pulls recent observations **within the alert window** and keeps a
  rolling record of them (`observation_store.json`), pruning anything older.
- **A single stray sighting is not an alert.** Individual sightings stream to
  the page as a low-key grey activity feed. An **alert** (red) fires only when a
  **spatial cluster** forms — enough sightings of the same species close
  together within the window. That's the "a new hotspot is forming" signal a
  ranger actually acts on.
- Once a cluster alerts, a **cooldown** suppresses repeat alerts for that same
  area + species for a configurable number of hours.
- On first run it **seeds** the window silently (no feed spam), but clustering
  still runs so a pre-existing hotspot can alert immediately.

## Alerting rules (spatial clustering)

Configured under `alert_rules` in `config.yaml`:

| Knob                | Meaning                                                   | Default |
|---------------------|-----------------------------------------------------------|---------|
| `min_occurrences`   | Sightings needed to form a cluster                        | 3       |
| `window_days`       | Only count sightings from the last N days                 | 7       |
| `cluster_radius_km` | Sightings must fall within this radius of each other      | 10      |
| `cooldown_hours`    | After a cluster alerts, stay quiet this long (same area)  | 24      |

Clusters are detected per species: 2 lanternflies + 1 ash borer in one spot is
**not** a cluster, because neither species hits the threshold on its own.

## Quick start

```bash
cd invasive-species-alert
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000> — new sightings stream in as plain text.
Health/status JSON is at <http://127.0.0.1:8000/healthz>.

### Test endpoints

- `GET /test-alert` — inject a synthetic **cluster** alert (red row) to verify
  the alert path end-to-end without waiting for a real cluster.
- `GET /test-sighting` — inject a single synthetic sighting (grey feed row).

## Configuration

Everything a deployer needs is in **`config.yaml`**:

- `bounding_box` — the area to watch (defaults to Pennsylvania, USA).
- `taxa` — the invasive species to watch, by iNaturalist `taxon_id`.
- `poll_interval_seconds` — how often to check (default 300s).
- `email` — optional SMTP alerts (off by default).

Find a species' `taxon_id` in its iNaturalist URL, e.g.
`inaturalist.org/taxa/324726-Lycorma-delicatula` → `324726`.

## Optional email alerts

Set `email.enabled: true` in `config.yaml` and fill in SMTP details and
`recipients`. Use an app password, not your real password, and do **not**
commit real secrets.

## Notes / limits

- iNaturalist asks for < 60 requests/min; the default 5-minute interval is
  well within that.
- State is a single JSON file; fine for one instance. For multiple instances
  or high scale you'd swap `SeenStore` for a shared database.
