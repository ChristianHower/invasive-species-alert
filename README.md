# Invasive Species Early Warning

A lightweight, **set-it-and-forget-it** early-warning service for invasive
species. It polls the public [iNaturalist API](https://api.inaturalist.org/v1/docs/)
for new observations of configured invasive taxa inside a geographic bounding
box and **pushes** alerts — first to a bare-bones live web page, and optionally
by email.

No API keys, no data-access requests. All data comes from open endpoints.

## How it works

```
iNaturalist API  ──poll──►  background poller  ──new sighting──►  notifiers
                                                                  ├─ web page (SSE)
                                                                  ├─ console
                                                                  └─ email (optional)
```

- The **poller** runs inside the web server process on a timer.
- It de-duplicates against observation IDs it has already seen
  (`seen_observations.json`), so you only get alerted once per sighting.
- On first run it **seeds** the seen-set silently (no backlog spam), then
  alerts only on genuinely new observations.

## Quick start

```bash
cd invasive-species-alert
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000> — new sightings stream in as plain text.
Health/status JSON is at <http://127.0.0.1:8000/healthz>.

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
