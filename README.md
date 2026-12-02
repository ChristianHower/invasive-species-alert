# Invasive Species Early Warning System

A lightweight, **set-it-and-forget-it** early-warning service for invasive
species. It polls the public [iNaturalist API](https://api.inaturalist.org/v1/docs/)
for introduced species observed in a region (Ohio by default), ranks them by how
fast they are spreading, and **pushes** alerts to a live web page and,
optionally, by email.

No API keys, no data-access requests. All data comes from open endpoints.

Design rationale and decisions:
[docs/superpowers/specs/2026-11-16-introduced-species-discovery-design.md](docs/superpowers/specs/2026-11-16-introduced-species-discovery-design.md).

## How it works

```
iNaturalist (introduced=true, place)  ──poll──►  discovery cycle
        │                                            │
        ├─ threat track  (species on threat_list.yaml)├─► spread score ─► ranked list (page)
        └─ new track     (few all-time records here)  └─► ALERT ─► page + email
```

Each poll (default every 15 minutes) runs one discovery cycle:

1. **Introduced-species pull.** Asks iNaturalist for species flagged
   `introduced=true` (and `captive=false`) in the configured place that have
   observations in the recent window. Nothing is hard-coded about *which*
   species; the list is discovered every cycle.
2. **Two tracks.** Each candidate lands on one of:
   - **threat** - it (or an ancestor taxon) is in `threat_list.yaml`.
   - **new** - not on the list, but it has at most `novelty_max_records`
     all-time observations in the place, or it is already being tracked as new.
   Common introduced species (honey bee, dandelion, house sparrow) have too many
   records to be "new" and are not on the list, so they never appear.
3. **Spread score.** For each tracked species the current window is compared with
   the prior one on a grid (see below).
4. **Ranking and alerts.** Assessments are ranked ALERT first, then by score,
   then by recent count, and pushed to the page. Alerts that pass the re-alert
   rules are also sent to the notifiers.

Individual sightings of tracked species stream to the page as a low-key activity
feed. Observations are fetched newest-first (`order=desc`, paged with
`id_below`), so if the page cap is ever hit it is the oldest lookback data that
is dropped, never the newest sightings.

**Cold start.** A store is "cold" until a cycle has completed successfully and
written `"seeded_complete": true` (plus the configured `place_id`). While cold,
the feed is seeded silently and no "new area" alerts fire, since there is no
history to compare against. A store file that is missing, corrupt, from before
this pipeline (no marker), from a crashed first cycle, or recorded for a
different `place_id` is discarded entirely and re-seeded; the old records are
not carried over. Stores that are already seeded for the same place resume
normally.

State (observations, baselines, grid cells, last alerts, new-track membership)
lives in `observation_store.json`. Observations dated before the lookback start
(today minus `spread_lookback_days`) are pruned at the end of each cycle; grid
cell history is never pruned.

## Alerting rules

### Spread score

```
score = weight_new_cells    * (cells occupied now that were not occupied before)
      + weight_observer_growth * log2(observer_growth)   # only if growth > 1
      + weight_cluster      * (1 if a spatial cluster exists else 0)
```

- Cells are `cell_km` squares; "new" means not seen in the lookback history.
- `observer_growth` is distinct observers in the current window over the prior
  window, adjusted for overall observing effort in the region.
- Observer growth only counts when there are at least
  `min_observers_for_growth` (3) distinct observers in the current window
  **and** more observers than the prior window; otherwise it is treated as 1.0
  (no signal). This keeps low-activity noise, and seasonal drops in overall
  effort that inflate the ratio, from scoring.
- A cluster is `min_occurrences` sightings within `cluster_radius_km` inside the
  recent window.

A species is an **ALERT** when its score is at or above `alert_threshold`, or on
a **first arrival**; otherwise it is **WATCH**.

| Config key (`config.yaml`)     | Meaning                                             | Default |
|--------------------------------|-----------------------------------------------------|---------|
| `place_id`                     | iNaturalist place to monitor (31 = Ohio)            | 31      |
| `poll_interval_seconds`        | Time between cycles                                 | 900     |
| `discovery.recent_window_days` | "Current" window for counts and spread              | 28      |
| `discovery.spread_lookback_days` | History kept for spread comparison                | 112     |
| `discovery.novelty_max_records`| Max all-time records to count as "new"              | 25      |
| `discovery.graduation_quiet_days` | Drop a new species after this long with no spread | 90      |
| `discovery.baseline_refresh_hours` | How often all-time counts are refreshed         | 24      |
| `spread.cell_km`               | Grid cell size                                      | 10      |
| `spread.weight_new_cells`      | Weight of newly occupied cells                      | 1.0     |
| `spread.weight_observer_growth`| Weight of observer growth                           | 2.0     |
| `spread.weight_cluster`        | Weight of the cluster signal                        | 1.0     |
| `spread.alert_threshold`       | Score that raises an ALERT                          | 2.0     |
| `spread.min_observers_for_growth` | Min current observers for growth to count        | 3       |
| `alert_rules.min_occurrences`  | Sightings needed to form a cluster                  | 3       |
| `alert_rules.cluster_radius_km`| Cluster radius                                      | 10      |
| `alert_rules.cooldown_hours`   | Quiet period before re-alerting a species           | 24      |

### First-arrival alerts

A new-track species whose all-time record count in the place is no larger than
its count in the lookback window has effectively just arrived (all its records
are recent). It alerts immediately as "First record in <area>", regardless of
score.

### 90-day graduation

A new-track species stays on the new track while it keeps showing spread (new
cells, a cluster, or growing observers). After `graduation_quiet_days` (90) with
no spread it graduates off the list. Threat-list species are never on the new
track.

### Re-alert rules

A species that already alerted is re-alerted only if it occupies a grid cell not
covered by the previous alert, or if the cooldown (`cooldown_hours`) has passed
**and** its score has risen above the score at the last alert. Otherwise it stays
quiet.

## Columbus filtered view

The page and `GET /api/results` show the ranked list filtered to species with
current-window sightings near a town. Defaults come from `default_town`,
`default_state` and `default_radius_mi` in `config.yaml` (Columbus, OH, 50 mi);
change them on the page or with query parameters:

```
/api/results?town=Dayton&state=OH&radius_mi=25
```

It is served from in-memory assessments and the store, with no extra iNaturalist
calls. `GET /api/towns?q=col` powers the town autocomplete.

**Ohio cities only.** The location setting accepts only cities in the monitored
state (`default_state`, `OH`). The autocomplete suggests only Ohio towns, a bare
city name such as `Springfield` resolves to the Ohio one, and any other `state`
returns `404` with `"Only Ohio cities are supported"`. To monitor a different
state, change `place_id`, `area_name` and `default_state` together.

The page lists species in two groups: **Known threats** (the threat track) and
**Potential threats** (the "new" track). The spread score is used internally to
decide ALERT vs watch and to rank, but is not shown.

Each result carries:

- `clusters` - for species with a current-window cluster near the chosen town,
  every cluster's member observations (link, observed date, location, ID
  status). The page shows these in a per-row dropdown.
- `observations` - for species with 2+ current-window sightings inside the
  radius, every one of them, newest first (link, observed date, location,
  distance in miles, ID status). The page shows these in an "All N sightings
  near you" dropdown.
- `triage` - `"starred"`, `"dismissed"` or `""`.

The response also includes `window_days` (the current window length, 28 by
default).

### Star / dismiss

Star a species to pin it to the top of its list, or dismiss it to mark it as
irrelevant. Dismissed species move into a collapsed "Dismissed" group (with a
restore button) and their live alerts are left out of the activity feed. Choices
are per species and persist in `triage.json` (gitignored), separate from the
observation store, so a cold re-seed never wipes them. Dismissing only affects
the page; email alerts, if enabled, are unchanged.

```
POST /api/triage  {"taxon_id": 324726, "status": "starred" | "dismissed" | "none"}
```

## Threat list

Known threats live in `threat_list.yaml`. Matching is on the iNaturalist taxon
id **or any ancestor id**, so a genus entry covers all its species.

To add an entry:

1. Find the taxon id in its iNaturalist URL, e.g.
   `inaturalist.org/taxa/324726-Lycorma-delicatula` -> `324726`.
2. Verify it at `https://api.inaturalist.org/v1/taxa/<id>` - the `name` should be
   the species you expect.
3. Append to `threat_list.yaml`:

   ```yaml
   - id: 324726
     name: "Spotted Lanternfly (Lycorma delicatula)"
     source: "Ohio Dept. of Agriculture quarantine pest"
   ```

Adding a species to the list while the service is running does not raise
spread alerts for its existing range: a threat taxon tracked for the first time
has its current cells recorded as already-occupied (seeded). Only new-track
species keep real first-seen dates.

The scientific name should appear in `name`; the service logs a warning if an id
resolves to a different taxon than the one listed.

## Quick start

```bash
cd invasive-species-alert
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. Health/status JSON is at `/healthz`.

### Test endpoints

- `GET /test-alert` - inject a synthetic ALERT row to verify the alert path.
- `GET /test-sighting` - inject a single synthetic sighting.

## Optional email alerts

Set `email.enabled: true` in `config.yaml` and fill in SMTP details and
`recipients`. Use an app password, not your real password, and do **not**
commit real secrets.

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Tests never touch the network.

### Live check

`scripts/live_check.py` runs one real cycle against the iNaturalist API with a
temporary store (a cold start) and prints the ranked list as
`[TRACK] [PRIORITY] scientific name - reason - score`:

```bash
.venv/bin/python -m scripts.live_check
```

It makes read-only requests at >=1s spacing (about 30-90s) and exits non-zero
unless Lycorma delicatula is on the threat track, honey bee, dandelion and house
sparrow are absent, and no cold-start "new area" alerts appear.

## Notes / limits

- iNaturalist asks for < 60 requests/min; requests are throttled to >=1s apart
  and retried (max 3) on 429/5xx.
- State is a single JSON file; fine for one instance. For multiple instances
  you would swap `ObservationStore` for a shared database.
