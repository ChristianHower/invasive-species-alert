# Introduced-Species Discovery & Spread Ranking — Design

Date: 2026-11-16
Status: Approved 2026-11-16
Branch: **`feature/introduced-species-discovery`** (new). It's branched from
`feature/location-time-clustering-settings` because it builds on that branch's
town/radius settings work. All implementation commits go here, and it is pushed
as its own branch, not onto the settings branch or `main`.

## 1. Intent

The program exists to **flag invasive-species threats and discover new ones as
they arrive**. The current build only watches a hand-picked list of taxa
(`config.yaml: taxa`), so it can never discover anything it wasn't told about.
That's the core flaw this redesign fixes.

The new pipeline:

1. Pulls observations of **every species iNaturalist marks as introduced** in
   the monitored place, rather than a fixed taxa list.
2. Sorts them into **two tracks**:
   - **Known threats:** introduced species on an authoritative threat list.
   - **New species:** introduced species that are rare or brand-new to the
     place.
   Everything else ("established" introduced species such as honey bee,
   dandelion and house sparrow) is ignored.
3. Ranks species within each track by **how fast they are spreading**. Spread
   raises priority on **both** tracks.

## 2. How we got here (decision log)

This section records the reasoning behind the redesign so reviewers of the
push can follow it.

1. **Fixed taxa list → can't discover.** The original MVP queried iNaturalist
   with `taxon_id=<3 configured ids>`, so unknown arrivals were invisible.
2. **iNaturalist has per-place native/introduced status.** Each taxon can carry
   an establishment status per place, and the observation endpoints accept
   `native=true|false`, `introduced=true`, and `endemic=true` filters. We
   checked this against the live API. Verified Pennsylvania counts (place 42,
   `captive=false`, last 14 days): 2,772 species total, 1,867 `native=true`,
   463 `introduced=true`, and the rest unlabeled.
3. **"Introduced" ≠ invasive ≠ threat.** Honey bee, dandelion, white clover,
   house sparrow and Spotted Lanternfly all carry the same `introduced` label.
   Alerting on "introduced + clustering" alone would be mostly noise.
4. **iNaturalist has no "invasive" signal.** The API spec (`/v1/swagger.json`)
   exposes only `native`, `introduced` and `endemic` booleans.
   `establishment_means=invasive` is silently ignored: it returns the same
   count as no filter and as a nonsense value (6,673 each). Threat status must
   come from outside iNaturalist.
5. **We filter on `introduced=true`, not `native=false`.** We first considered
   "not native" so unlabeled species wouldn't be missed. The data showed the
   unlabeled group (~2,050 species in PA since Oct 1) is overwhelmingly native
   fungi, mosses, slime molds and genus-level IDs that nobody has curated. It's
   noise, not hidden invaders. Accepted trade-off: a truly new arrival might
   have no PA label yet. Many inherit "introduced" from a larger region (the
   lanternfly's status came from North America), which reduces that risk.
   Covering unlabeled species is a later enhancement (see §9).
6. **Two tracks.** Known threats come from an authoritative list. New species
   come from novelty: few or no prior records in the place.
7. **Spread rate must correct for observer effort.** Raw counts track how many
   people are out with phones (season, weekends, City Nature Challenge). We
   measure **range growth** (new grid cells occupied), **effort-normalized
   observer growth**, and **clustering**, not raw counts.
8. **Spread applies to both tracks.** A known threat reaching a new county is
   the classic early-warning event.
9. **Unconfirmed IDs are accepted on the new-species track.** Waiting for
   research grade delays warnings by weeks. We show confirmation status
   (`quality_grade`) instead of filtering on it.
10. **Two-stage fetch for scale.** About 960 introduced species are observed in
    PA in six weeks, and PA has about 794k introduced observations all-time. A
    cheap `species_counts` pass finds candidates, then full observations are
    fetched only for tracked species.
11. **Existing config bug found.** `config.yaml` taxon `53547` is **American Elm**
    (native), not Emerald Ash Borer (`70057`). `57247` is not Tree of Heaven
    (`57278`). The seed threat list in this design uses the verified IDs.
12. **Region by iNaturalist place, not bounding box.** The PA bounding box
    returns 1,088 introduced species versus 960 for place 42, because the
    rectangle spills into NY, NJ, OH and others. Novelty ("new to this place")
    is only meaningful against a real place.
13. **Primary region is Ohio (place 31), default town Columbus.** The owner
    chose this. Ohio's introduced-species volume (~800 species per 6 weeks) is
    close to Pennsylvania's, so the API budget holds.
14. **Town/radius search becomes a filtered view of the statewide results.**
    Running the full pipeline per search would cost 30+ API calls (tens of
    seconds) and starve the background poller. Novelty and spread also only
    make sense against the persisted statewide history. Trade-off: free-form
    date-range browsing back to 2008 is removed.
15. **New species stay tracked past 25 records.** They drop off only after
    90 days with no spread. Otherwise a fast-spreading newcomer would vanish
    exactly when it matters.
16. **Builder-review fixes (designer's calls).** A cold start counts zero
    new cells, to prevent a restart alert burst. First arrival compares two
    counts drawn from the same `species_counts` query, refreshed each cycle for
    new-track taxa.

## 3. Goals, non-goals, anti-goals

**Goals**
- Discover introduced species new to the place without anyone listing them.
- Alert on known threats when they spread (new areas, rising activity).
- Rank both tracks so the most urgent item is on top.
- Stay within iNaturalist's rate guidance (~1 request/sec, < 60/min).
- Keep the "edit only `config.yaml`" deployer experience.

**Non-goals (this build)**
- Using an external authoritative source to decide whether something is
  native. iNaturalist's labels are trusted as they are.
- Automatically compiling threat lists from government sites. The list is a
  curated data file.
- Handling unlabeled species (§9).
- A redesigned UI. The page gains the new data with minimal changes.
- Multi-instance or database storage.

**Anti-goals: failure even if it "works"**
- A feed dominated by honey bees, dandelions or sparrows.
- Repeated alerts for the same thing with no new information.
- Any alert that hides whether its identification is confirmed.
- Hammering the iNaturalist API (rate-limit bans end the project).

## 4. Constraints (verified against the live API, 2026-11-16)

| Fact | Value |
|---|---|
| Base URL | `https://api.inaturalist.org/v1` |
| Establishment filters | `introduced=true`, `native=true/false`, `endemic=true` (booleans only) |
| `captive=false` | excludes cultivated/captive observations |
| `/observations/species_counts` max `per_page` | 500 (higher values clamp to 500) |
| `/observations` max `per_page` | 200 |
| Deep paging | `order_by=id&order=asc&id_above=<last id>` works; avoid `page=` beyond 10k results |
| `species_counts` with `taxon_id=a,b,c` and no date | all-time count per taxon in the place |
| Observation fields used | `id`, `quality_grade` (`research`/`needs_id`/`casual`), `observed_on`, `created_at`, `location` ("lat,lng"), `user.id`, `user.login`, `taxon.id`, `taxon.name`, `taxon.preferred_common_name`, `taxon.rank`, `taxon.ancestor_ids`, `place_guess` |
| Total observation volume in a window | `/observations?place_id=..&d1=..&per_page=0` → `total_results` |
| Place lookup | `/places/autocomplete?q=Ohio` → **id 31** (admin_level 10). (Pennsylvania is 42.) Counties are admin_level 20. |
| Ohio volume (since 2026-10-01, `captive=false`) | 5,650 species; 806 `introduced=true`; 3,771 `native=true`; 559,837 introduced observations all-time |
| Seed threats in Ohio | all three are `introduced` with Ohio-level status. All-time counts: lanternfly 6,025; tree-of-heaven 3,394; emerald ash borer 414 |
| Rate guidance | ~1 req/sec, < 60 req/min, a descriptive `User-Agent` |

Python 3.9+ compatibility must be preserved (`state.py` already works around
`fromisoformat` and `Z`). No new runtime dependencies.

## 5. Approaches considered

| Approach | Trade-off | Verdict |
|---|---|---|
| **A. Keep fixed taxa list, add more taxa** | Simple, but can never discover anything. | Rejected: fails the core goal. |
| **B. Pull everything, drop natives (`native=false`)** | Catches unlabeled species, but ~2/3 of results are unlabeled natives (fungi, mosses). | Rejected: noise. |
| **C. Pull `introduced=true`, two tracks, spread ranking** | Misses unlabeled new arrivals; needs a curated threat list. | **Chosen.** |

Within C, **two-stage fetch** (species_counts → targeted observations) was
chosen over "fetch all introduced observations every poll" for API cost.

## 6. The design

### 6.1 Region

The poller monitors one **iNaturalist place** (`place_id`). The default is
**Ohio, place 31** (owner's decision). All API calls use `place_id`. The
`bounding_box` config and every bbox code path in the poller are removed.

**Town/radius search becomes a filtered view** (owner's decision, after builder
review). `/api/results` no longer queries iNaturalist at all. It returns the
poller's latest ranked assessments, restricted to taxa with at least one
**current-window** sighting within `radius_mi` of the chosen town. The radius
check uses `geo.within_radius_miles` against the observation store.
- Parameters: `town`, `state`, `radius_mi`. The `since`/`until` parameters
  and the date picker in the UI are **removed**.
- Default town is **Columbus, OH** (in `app/data/us_cities.json` at
  39.99226, -82.99188), and the default radius is 50 mi. The UI pre-fills these.
- Each returned assessment is the statewide one, plus a `nearby_count` field
  (current-window sightings inside the radius). Rows sort the same way as the
  main page.
- If the town's center falls outside the monitored place, return an empty list
  with `"error": "Outside the monitored area (Ohio)"`. Approximate the
  boundary as "no tracked sighting within the radius"; an exact polygon check
  isn't needed.
- It has no effect on alert state, uses no API budget and returns instantly.
- `fetch_observations_for_area`, `bbox_around` and `EARLIEST_DATA_DATE` usage in
  `/api/results` are deleted. `geo.py` keeps `bbox_around` but nothing needs to
  call it.

### 6.2 Pipeline (one assessment cycle)

Runs every `poll_interval_seconds` (new default **900**; spread is a
days-scale signal, so 5 minutes is wasted calls).

**Stage 1 — Candidates.**
`GET /observations/species_counts?place_id=P&introduced=true&captive=false&d1=<today - recent_window_days>&per_page=500`,
paged until all results are read. The output is a list of
`(taxon_id, name, common_name, rank, ancestor_ids, recent_count)`. Keep only
`rank` in {`species`, `subspecies`, `variety`, `form`, `hybrid`, `complex`}.
Genus-level IDs are dropped because they're too coarse to judge.

**Stage 2 — Baselines (cached).**
For each candidate without a fresh baseline (older than
`baseline_refresh_hours`, default 24), fetch its **all-time count in the
place**:
`GET /observations/species_counts?place_id=P&captive=false&taxon_id=<up to 100 ids comma-joined>&per_page=500`.
Store `all_time_count` and `fetched_at` per taxon.

**Stage 3 — Classify.** For each candidate:
- **threat** if `taxon_id` or any of its `ancestor_ids` is in the threat list.
  Genus-level threat entries therefore cover their species.
- else **new** if `all_time_count <= novelty_max_records` (default 25), **or**
  if the taxon is already in the persisted `new_track` set (see below).
- else **established**, which is dropped and not stored, streamed or alerted.

**Staying on the new track** *(owner's decision)*. A species that enters
the new track stays there after it passes 25 records. Fast-spreading
newcomers cross that line exactly when they matter most. Persist
`new_track: {taxon_id: {"since": iso, "last_spread_at": iso}}`:
- Add a taxon when it is first classified **new** by the record-count rule.
- Each cycle, set `last_spread_at = now` if the taxon shows spread: `new_cells > 0`
  or `has_cluster`, or `observer_growth > 1.0`.
- Remove a taxon (it becomes **established**) when
  `now - last_spread_at > graduation_quiet_days` (default **90**).
- A taxon that is also on the threat list is classified **threat**. Threat
  takes precedence, and its `new_track` entry is ignored.

**Stage 4 — Observations for tracked species.**
For all threat and new taxa, fetch observations since
`today - spread_lookback_days` (default 56):
`GET /observations?place_id=P&captive=false&taxon_id=<batch of up to 100>&d1=..&order_by=id&order=asc&id_above=<cursor>&per_page=200`.
Upsert into the observation store. On later cycles, a per-batch
`id_above` cursor is optional; re-fetching the lookback is acceptable if
volume stays under ~20 requests per cycle. The builder decides whether to add
the cursor.

**Stage 5 — Effort baseline.** Two cheap calls give total observations in the
place (all taxa, `captive=false`) for the **current window**
(`recent_window_days`) and the **prior window** of the same length
immediately before it. `effort_ratio = current_total / max(prior_total, 1)`.

**Stage 6 — Spread metrics, per tracked taxon** (from the store; no API):
- `cells_current`: set of grid cells (§6.4) with ≥1 sighting in the current
  window.
- `new_cells`: cells in `cells_current` that were **never** occupied by this
  taxon before the current window. Uses the persistent cell history (§6.5),
  not only the 56-day store.
- `observers_current`, `observers_prior`: distinct `user.id` in current vs.
  prior window.
- `observer_growth = (observers_current / max(observers_prior, 1)) / max(effort_ratio, 0.1)`
- `clusters`: run the existing `clustering.cluster_records` over the taxon's
  current-window records with the configured `cluster_radius_km` and
  `min_occurrences`. `has_cluster = len(clusters) > 0`.
- `spread_score = 1.0 * len(new_cells) + 2.0 * max(0, log2(observer_growth)) + 1.0 * has_cluster`

The weights are config knobs (§6.7). The formula is intentionally simple and
transparent so a ranger can see why something ranks high.

**Stage 7 — Decide priority.**

| Track | Condition | Priority |
|---|---|---|
| new | **first arrival**: `all_time_count <= lookback_count` (see note) | **ALERT** |
| new | `spread_score >= alert_threshold` | **ALERT** |
| new | otherwise | **WATCH** |
| threat | `spread_score >= alert_threshold` (default 2.0) | **ALERT** |
| threat | otherwise | **WATCH** |

**First-arrival note** *(designer's call, settled after builder review)*. The
two counts must come from the same definition, or the test silently fails.
- `lookback_count` is the number of the taxon's observations in the
  place with `captive=false` and observed date within `spread_lookback_days`.
  Count it with a `species_counts` call using the same filters as the baseline
  plus `d1`, **not** from the local store. The store drops records without
  coordinates; `species_counts` doesn't.
- For **new-track taxa**, refresh `all_time_count` and `lookback_count`
  **every cycle**. There are few of them, so it's one batched call each.
  Threat taxa keep the 24h baseline cache.
- Use `<=` rather than `==` to absorb small timing differences between the
  two calls.

- **ALERT** goes loud to the page, email and console.
- **WATCH** appears in a ranked list on the page and isn't pushed.
- Within each track, sort by priority (ALERT first), then `spread_score`
  descending, then `recent_count` descending.

**Stage 8 — Re-alert suppression.** Per taxon, persist `last_alert_at`,
`last_alert_score` and `last_alert_cells` (the set of cells). A taxon at
ALERT is pushed again only if:
- it has never alerted, or
- it now occupies a cell not in `last_alert_cells` (new territory), or
- `cooldown_hours` has passed **and** `spread_score > last_alert_score`.

This replaces the grid-cell cooldown key in `clustering.cluster_cooldown_key`.

**Sightings feed.** Newly stored observations of tracked taxa (threat or new)
stream as `sighting` events, as today. On the very first cycle the store is
seeded silently, as today. Established species never reach the feed.

### 6.3 Data shapes

New dataclass in `app/models.py`:

```python
@dataclass
class SpeciesAssessment:
    taxon_id: int
    scientific_name: str
    common_name: str
    track: str                 # "threat" | "new"
    priority: str              # "ALERT" | "WATCH"
    reason: str                # human-readable, e.g. "First record in Ohio"
                               #   or "Spread into 2 new areas; observers up 3.1x"
    recent_count: int          # observations in current window
    all_time_count: int        # all-time observations in the place
    new_cells: int
    cells_current: int
    observers_current: int
    observers_prior: int
    observer_growth: float
    has_cluster: bool
    spread_score: float
    confirmed_count: int       # research-grade obs in current window
    unconfirmed_count: int     # needs_id + casual in current window
    threat_source: str         # threat-list "source" text, "" for new track
    latest_observation_url: str
    center_lat: float | None   # centroid of current-window sightings
    center_lng: float | None
    assessed_at: str           # ISO timestamp
```

`ObservationRecord` (in `state.py`) gains `user_id: int` and
`quality_grade: str`, both with defaults so old store files still load.
`Threat` gains `quality_grade` and `track`. `ClusterAlert` remains, since the
clustering engine still returns it, but is no longer the alert unit.

### 6.4 Grid cells

One cell is a square of `cell_km` (default = `cluster_radius_km`, i.e. 10 km)
using the same snapping math as `clustering._cluster_key`:
`cell_deg = max(cell_km / 111.0, 0.01)`; key `f"{round(lat/cell_deg)}:{round(lng/cell_deg)}"`.
Extract this into a shared `cell_key(lat, lng, cell_km)` helper.

### 6.5 Persistence (`observation_store.json`)

Extend `ObservationStore` with:
- records retained for `spread_lookback_days` (not `window_days`)
- `baselines: {taxon_id: {"all_time_count": int, "fetched_at": iso}}`
- `cell_history: {taxon_id: {cell_key: first_seen_iso}}`. This is **never
  pruned**, and it's what makes `new_cells` mean "never seen before".
- `alerts: {taxon_id: {"at": iso, "score": float, "cells": [cell_key,...]}}`
- `new_track: {taxon_id: {"since": iso, "last_spread_at": iso}}` (§6.2 Stage 3)

Write atomically as today. Existing cooldown data may be discarded on
upgrade.

**Cell-history bootstrap** *(designer's call, settled after builder review)*.
`cell_history` stores the **first-seen observed date** per cell, not a plain
set. Two cases:

- **System cold start** (the store file is empty or missing, i.e. the same
  condition as today's silent seeding run). Write every lookback cell for every
  tracked taxon into history, but stamp it as `seeded`. Seeded cells never
  count as new, so **0 new cells for every taxon on the first cycle** and no
  restart alert burst. Restarts with an existing store file are not cold
  starts.
- **Taxon first tracked while the system is already running** (e.g. a species
  just entered the candidate list). Record its lookback cells with their real
  first-seen dates. Cells whose first-seen date falls inside the current window
  **do** count as new. A genuine new arrival spreading in its first 14 days
  therefore shows spread.

A cell is "new" iff it isn't `seeded` and its first-seen date is inside the
current window.

### 6.6 Threat list

New data file **`threat_list.yaml`** at the project root, next to
`config.yaml`:

```yaml
# Known invasive threats for this region. Matching is on iNaturalist taxon id
# OR any ancestor id, so a genus entry covers all its species.
# Verify ids at https://api.inaturalist.org/v1/taxa/<id>
- id: 324726
  name: "Spotted Lanternfly (Lycorma delicatula)"
  source: "Ohio Dept. of Agriculture quarantine pest (owner to verify)"
- id: 70057
  name: "Emerald Ash Borer (Agrilus planipennis)"
  source: "USDA APHIS regulated pest"
- id: 57278
  name: "Tree-of-heaven (Ailanthus altissima)"
  source: "Ohio Dept. of Agriculture invasive plant list (owner to verify)"
```

Ship only these three verified entries. **Expanding the list is a data task
for the project owner, not the builder** (§8).

`config.yaml: threat_list_path` points at it (default `threat_list.yaml`). For
backward compatibility, if `config.yaml` still has a `taxa:` section, load it
as additional threat-list entries and log a deprecation warning. The bad IDs
53547 and 57247 in the current `config.yaml` are removed.

At startup, validate each threat-list id with `GET /v1/taxa/<id>`. If the
returned scientific name doesn't appear in the entry's `name`, log a loud
warning. Don't crash. This catches exactly the bug we found.

### 6.7 Configuration (`config.yaml`)

```yaml
place_id: 31                      # iNaturalist place (Ohio)
area_name: "Ohio, USA"
default_town: "Columbus"          # pre-filled in the town/radius filter
default_state: "OH"
default_radius_mi: 50
poll_interval_seconds: 900
threat_list_path: "threat_list.yaml"

discovery:
  recent_window_days: 14          # "current" window for counts & spread
  spread_lookback_days: 56        # history kept for spread comparison
  novelty_max_records: 25         # <= this many all-time records => "new" track
  graduation_quiet_days: 90       # drop a "new" species after this long with no spread
  baseline_refresh_hours: 24

spread:
  cell_km: 10
  weight_new_cells: 1.0
  weight_observer_growth: 2.0
  weight_cluster: 1.0
  alert_threshold: 2.0

alert_rules:                      # retained; feeds has_cluster
  min_occurrences: 3
  cluster_radius_km: 10
  cooldown_hours: 24

email: { ... unchanged ... }
```

- `bounding_box` is removed. If it's present, ignore it and log a deprecation
  warning.
- `taxa` and `per_page` are deprecated.
- `window_days` is superseded by `discovery.recent_window_days`. Accept it as
  an alias if present.

### 6.8 Module layout

| File | Change |
|---|---|
| `app/inaturalist.py` | Add a throttled client: ≥1.0s between requests (module-level async lock + timestamp) and retry on 429/5xx with exponential backoff (3 tries). Add `fetch_introduced_species_counts(region, d1)`, `fetch_all_time_counts(region, taxon_ids)`, `fetch_observations_for_taxa(region, taxon_ids, d1)`, `fetch_total_observations(region, d1, d2)`, `fetch_taxon(id)`. All paginate fully, subject to the page cap in §6.9. Delete `fetch_observations_for_area` and `fetch_recent_observations`. |
| `app/discovery.py` (new) | Pure functions with no I/O: `classify(candidates, baselines, threat_index, rules)`, `spread_metrics(records, cell_history, window bounds, effort_ratio, rules)`, `decide_priority(...)`, `should_alert(assessment, last_alert, rules, now)`. Builds `SpeciesAssessment`s. |
| `app/threats.py` (new) | Load and validate the threat list. `ThreatIndex.match(taxon_id, ancestor_ids) -> entry | None`. |
| `app/poller.py` | Orchestrates stages 1–8 by calling `inaturalist` + `discovery` + `state`. Keeps `last_poll_at`, `last_poll_error`, `recent_sightings`, and replaces `recent_clusters` with `recent_alerts` and `assessments` (latest full ranked list). |
| `app/state.py` | Changes per §6.5. |
| `app/config.py` | New sections, deprecation handling, and `threat_list_path`. |
| `app/clustering.py` | Unchanged API. Extract `cell_key` (§6.4). |
| `app/notifiers.py` | Protocol becomes `notify_sighting(Threat)` + `notify_alert(SpeciesAssessment)`. SSE event names are `sighting` and `alert`, plus a new `assessments` event carrying the full ranked list after each cycle. Email subject: `[Invasive species ALERT] <common name> — <reason>`, with the confirmation status in the body. |
| `app/main.py` | Page: two ranked lists, **Known threats** and **New species**. Each row shows priority badge, name, reason, spread score, recent/all-time counts, confirmed vs. unconfirmed. Keep the existing grey sighting feed. `/healthz` adds counts per track. `/test-alert` sends a synthetic `SpeciesAssessment`. `/api/results` becomes the filtered view in §6.1. Its response is `{center, radius_mi, assessments: [SpeciesAssessment + nearby_count], counts: {threat, new, alert}, error}`. The settings UI drops the date picker and pre-fills Columbus, OH / 50 mi. |
| `README.md` | Replace "How it works" and "Alerting rules" to describe the new pipeline. Link to this design doc. |

Page sketch:

```
Ohio, USA — last check 14:05 · 2 alerts · 11 watching
Near: [Columbus, OH ▾]  within [50] mi
────────────────────────────────────────────────────────────
KNOWN THREATS
 [ALERT] Spotted Lanternfly — spread into 2 new areas; observers 3.1x
         score 4.3 · 49 recent (12 near you) / 6,025 all-time · 41 confirmed / 8 unconfirmed
 [watch] Tree-of-heaven — score 0.0 · 12 recent
NEW SPECIES
 [ALERT] Xus yus — first record in Ohio (UNCONFIRMED ID)
 [watch] ...
────────────────────────────────────────────────────────────
recent sightings (grey feed, as today)
```

### 6.9 API budget per cycle (Ohio, about the same as PA: ~800 introduced species per 6 weeks)

| Stage | Calls |
|---|---|
| 1 candidates | 2 (≈960 species / 500) |
| 2 baselines | ≤10 on refresh days (≈960 / 100); ~0 otherwise |
| 4 observations | ~5–20 (tracked taxa only; threat species dominate volume) |
| 5 effort | 2 |
| **Total** | **~10–35 calls per 15 min**, ~1 req/sec when active |

If Stage 4 for a high-volume threat (lanternfly) exceeds 20 pages in one cycle,
cap at 20 pages and continue from the `id_above` cursor next cycle.

## 7. Testing

Match the existing style (plain `python test_*.py` scripts with `assert` and
`PASS` prints, no pytest dependency) or add pytest. That choice is left to the
builder. Required coverage:

- **`discovery.classify`:** a threat by exact id; a threat by ancestor id; new
  (≤25 all-time); established (dropped); a genus-rank candidate dropped.
- **`spread_metrics`:** new cells vs. history; the bootstrap rule (first-tracked
  taxon gives 0 new cells); observer growth normalized by effort; cluster
  detection reuses `cluster_records`.
- **Priority table:** each row of §6.2 Stage 7, including first arrival.
- **`should_alert`:** never alerted; same cells within cooldown (no alert); new
  cell within cooldown (alert); cooldown expired with a higher score (alert);
  expired with the same score (no alert).
- **Threat-list validation:** a name mismatch logs a warning.
- **Store:** old-format `observation_store.json` loads without crashing; cell
  history survives prune.
- **`inaturalist`:** pagination and throttle tested with a fake transport
  (`httpx.MockTransport`). No live network in tests.
- Update `test_clustering.py` and `smoke_test.py` for the renamed
  events/fields.
- **`new_track` graduation:** a taxon crossing 25 records stays new; a taxon
  quiet for 91 days drops to established; spread resets the clock; threat
  takes precedence.
- **`/api/results` filter:** only taxa with a current-window sighting inside
  the radius are returned; `nearby_count` is correct; an out-of-area town
  returns the error; no network calls are made.
- **One manual live check** (documented in README): run against place 31 and
  confirm that honey bee, dandelion and house sparrow do **not** appear, and
  that lanternfly appears on the threat track.

## 8. Decided vs. left to the builder

**Decided (do not revisit):** region Ohio (place 31); `/api/results` as a
filtered view with Columbus default; new-track retention with 90-day
graduation; the `introduced=true` filter; two tracks;
spread on both tracks; unconfirmed IDs accepted and labeled; the two-stage
fetch; region by `place_id`; the formulas, defaults and priority table above;
the threat-list file format; and the seed contents.

**Left to the builder:** internal function signatures beyond those named;
whether to add an `id_above` cursor across cycles; HTML/CSS details within the
sketch; test framework; and log wording.

**Owner's task (not the builder's):** expanding `threat_list.yaml` from the
Ohio Dept. of Agriculture invasive plant and quarantine-pest lists, ODNR, and
USDA APHIS, with IDs
verified via the API.

## 9. Future work (out of scope)

- Covering unlabeled species: check species with no Ohio status against the
  threat list, or flag unlabeled species whose parent region marks them
  introduced.
- Per-county novelty (first record in a *county*, not just the state).
- Tuning the spread weights from real alert history.
