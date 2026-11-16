# Introduced-Species Discovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the fixed-taxa watch list with a pipeline that pulls every
introduced species in Ohio from iNaturalist, sorts them into known-threat and
new-species tracks, ranks them by effort-normalized spread, and alerts on the
ones that matter.

**Architecture:** A throttled iNaturalist client (`inaturalist.py`) feeds a
poller (`poller.py`) that runs an 8-stage cycle. All decisions are pure
functions in `discovery.py`. Persistent state (observations, baselines, cell
history, alert memory, new-track membership) lives in `state.py`'s JSON store.
The web page shows two ranked lists, and `/api/results` becomes a zero-API
filtered view by town/radius.

**Tech Stack:** Python 3.9, FastAPI, httpx (async, `MockTransport` in tests),
PyYAML, pytest (dev only).

**Spec:** `docs/superpowers/specs/2026-11-16-introduced-species-discovery-design.md`.
Read it before starting any task. Section references (§) below point into it.

## Global Constraints

- Work on branch `feature/introduced-species-discovery`. Never commit to `main` or `feature/location-time-clustering-settings`.
- Python **3.9.6** (`.venv/bin/python`). Every module keeps `from __future__ import annotations`. No runtime `X | Y` unions outside annotations; use `Optional[...]` in `isinstance`/casts.
- No new **runtime** dependencies. pytest goes in a new `requirements-dev.txt` only. No pytest-asyncio: async tests use `asyncio.run(...)`.
- iNaturalist base `https://api.inaturalist.org/v1`. At least 1.0s between requests. Max 3 retries on 429/5xx/transport errors.
- `per_page`: 500 for `/observations/species_counts`, 200 for `/observations`. Batch at most 100 taxon ids per request.
- Every observation query carries `captive=false`. Observation fetches also carry `geo=true`.
- Region: `{"place_id": cfg.place_id}`. Default place **31 (Ohio)**. No bounding boxes anywhere in the pipeline.
- Defaults (§6.7): poll 900s; recent window 14d; lookback 56d; novelty max 25; graduation 90d; baseline refresh 24h; cell 10 km; weights 1.0 / 2.0 / 1.0; alert threshold 2.0; min_occurrences 3; cluster radius 10 km; cooldown 24h; default town Columbus, OH, 50 mi.
- Tests live in `tests/`, run with `.venv/bin/python -m pytest`. No live network in tests.
- **`app/main.py` and `smoke_test.py` are expected to be broken from Task 1 until Task 10 fixes them.** Each task's own tests must pass; don't fix `main.py` early.

## Review Focus

1. **iNaturalist returns 429 or 5xx mid-cycle.** The cycle should record `last_poll_error`, keep the previous assessments on the page, and not corrupt the store. Test: Task 8 `test_cycle_api_failure_keeps_previous_assessments`.
2. **Observations with no coordinates or no `observed_on`.** They must not crash cell/cluster math. They're excluded from cells but still counted by `species_counts`. Test: Task 6 `test_records_without_coords_are_ignored`.
3. **Store file from the old build** (`records` + `cooldowns` only, no new fields on records). It must load, so a restart after upgrade isn't a crash or a cold start. Test: Task 3 `test_loads_old_format_store`.
4. **A taxon on the threat list is also on `new_track`.** It must be classified threat, with the new_track entry dropped. Test: Task 5 `test_threat_beats_new_track`.
5. **Town outside Ohio, or an unknown town, in `/api/results`.** Return a clear error, not a 500 or a silently empty list. Test: Task 10 `test_results_unknown_town_404` and `test_results_outside_area`.

---

### Task 1: Test harness, config, threat list file

**Files:**
- Create: `requirements-dev.txt`, `tests/__init__.py` (empty), `tests/conftest.py`, `tests/test_config.py`, `threat_list.yaml`
- Modify: `app/config.py`, `config.yaml`, `.gitignore` (add `.pytest_cache/`)
- Move: `test_clustering.py` → `tests/test_clustering.py` (`git mv`; it already uses plain `assert` functions, so pytest picks it up. Keep its `if __name__` block.)

**Interfaces:**
- Produces (in `app/config.py`):
  - `Discovery(recent_window_days=14, spread_lookback_days=56, novelty_max_records=25, graduation_quiet_days=90, baseline_refresh_hours=24.0)`
  - `Spread(cell_km=10.0, weight_new_cells=1.0, weight_observer_growth=2.0, weight_cluster=1.0, alert_threshold=2.0)`
  - `AlertRules(min_occurrences=3, window_days=14, cluster_radius_km=10.0, cooldown_hours=24.0)`. This keeps its existing shape. The loader sets `window_days = discovery.recent_window_days`.
  - `Config` fields: `poll_interval_seconds: int, place_id: int, area_name: str, threat_list_path: str` (absolute), `default_town: str, default_state: str, default_radius_mi: float, discovery: Discovery, spread: Spread, alert_rules: AlertRules, email: EmailConfig, legacy_taxa: List[Taxon]`
  - `Taxon(id, name)` stays.
  - Removed: `bounding_box`, `taxa`, `per_page`, `taxon_ids`, `taxon_name`.
  - `load_config(path: Optional[str] = None) -> Config`

- [ ] **Step 1: Create `requirements-dev.txt`** containing `-r requirements.txt` and `pytest==8.3.3`. Run `.venv/bin/pip install -r requirements-dev.txt`. Expected: pytest installs.

- [ ] **Step 2: Write `tests/conftest.py`** with a `write_config(tmp_path, text: str) -> str` helper fixture that writes `config.yaml` into `tmp_path` and returns its path.

- [ ] **Step 3: Write failing tests in `tests/test_config.py`**

```python
def test_defaults(write_config):
    cfg = load_config(write_config("place_id: 31\n"))
    assert cfg.place_id == 31
    assert cfg.poll_interval_seconds == 900
    assert cfg.discovery.recent_window_days == 14
    assert cfg.discovery.spread_lookback_days == 56
    assert cfg.discovery.novelty_max_records == 25
    assert cfg.discovery.graduation_quiet_days == 90
    assert cfg.spread.alert_threshold == 2.0
    assert cfg.alert_rules.window_days == 14
    assert (cfg.default_town, cfg.default_state, cfg.default_radius_mi) == ("Columbus", "OH", 50.0)

def test_place_id_required(write_config):
    with pytest.raises(ValueError, match="place_id"):
        load_config(write_config("area_name: x\n"))

def test_threat_list_path_resolved_relative_to_config(write_config, tmp_path):
    cfg = load_config(write_config("place_id: 31\nthreat_list_path: tl.yaml\n"))
    assert cfg.threat_list_path == str(tmp_path / "tl.yaml")

def test_legacy_taxa_and_window_alias(write_config, capsys):
    cfg = load_config(write_config(
        "place_id: 31\ntaxa:\n  - {id: 1, name: A}\n"
        "alert_rules: {window_days: 9}\nbounding_box: {swlat: 1, swlng: 1, nelat: 2, nelng: 2}\n"))
    assert [t.id for t in cfg.legacy_taxa] == [1]
    assert cfg.discovery.recent_window_days == 9
    out = capsys.readouterr().out
    assert "deprecated" in out and "taxa" in out and "bounding_box" in out
```

- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/test_config.py -v`. Expected: FAIL (`place_id` attribute missing).

- [ ] **Step 5: Rewrite `load_config`** to the interfaces above. Rules:
  - `discovery.recent_window_days` wins over the `alert_rules.window_days` alias.
  - Deprecation warnings are `print(f"[config] deprecated: ...", flush=True)`, one per deprecated key (`taxa`, `per_page`, `bounding_box`, `alert_rules.window_days`).
  - A missing `place_id` raises `ValueError("config.yaml must set place_id (iNaturalist place id)")`.

- [ ] **Step 6: Rewrite `config.yaml`** to the §6.7 block, with the existing explanatory-comment style. Remove `taxa`, `bounding_box` and `per_page`. The old IDs 53547/57247 must not appear anywhere.

- [ ] **Step 7: Create `threat_list.yaml`** with exactly the three entries and header comment from §6.6 (ids 324726, 70057, 57278, with the Ohio "owner to verify" sources).

- [ ] **Step 8: Run** `.venv/bin/python -m pytest tests -v`. Expected: test_config and test_clustering all PASS.

- [ ] **Step 9: Commit** `feat(config): Ohio place, discovery/spread settings, threat_list.yaml`

---

### Task 2: Threat list loading and validation

**Files:**
- Create: `app/threats.py`, `tests/test_threats.py`

**Interfaces:**
- Consumes: `Taxon` from `app.config`.
- Produces:
  - `ThreatEntry(id: int, name: str, source: str = "")` (dataclass)
  - `ThreatIndex(entries: List[ThreatEntry])` with `.match(taxon_id: int, ancestor_ids: Iterable[int]) -> Optional[ThreatEntry]` (exact id first, then ancestors in order given), `.entries`, `__len__`
  - `load_threat_list(path: str, legacy: Sequence[Taxon] = ()) -> ThreatIndex`
  - `async validate_threat_list(index: ThreatIndex, fetch_taxon: Callable[[int], Awaitable[Optional[dict]]]) -> List[str]`

- [ ] **Step 1: Write failing tests**
  - `test_match_exact_and_ancestor`: an index with genus 12345 and species 324726. `match(324726, [1, 2])` returns the 324726 entry; `match(999, [5, 12345])` returns the 12345 entry; `match(999, [5])` returns `None`.
  - `test_load_file_plus_legacy_dedup`: a yaml with id 1 "A". Legacy `[Taxon(1,"old"), Taxon(2,"B")]`. Result ids `{1, 2}`; the entry for 1 has name "A" (file wins); the entry for 2 has source `"config.yaml taxa (deprecated)"`.
  - `test_missing_file_gives_empty_index_with_warning(capsys)`: `len == 0`, and the output contains `"[threats] WARNING"`.
  - `test_validate_flags_name_mismatch`: entries `(53547, "Emerald Ash Borer (Agrilus planipennis)")` and `(70057, "Emerald Ash Borer (Agrilus planipennis)")`. The fake fetch returns `{"name": "Ulmus americana"}` for 53547 and `{"name": "Agrilus planipennis"}` for 70057. The result has exactly one warning, and it contains `"53547"` and `"Ulmus americana"`.
  - `test_validate_flags_unknown_taxon`: fetch returns `None`, giving one warning containing `"not found"`.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_threats.py -v`. Expected: FAIL (module missing).

- [ ] **Step 3: Implement `app/threats.py`.** The match is a case-insensitive substring test of `taxon["name"]` in `entry.name`. Each warning is also printed with the prefix `[threats] WARNING`. Validation never raises.

- [ ] **Step 4: Run** the same command. Expected: PASS.

- [ ] **Step 5: Commit** `feat(threats): threat list index with ancestor matching and id validation`

---

### Task 3: Models, grid cells, and the extended store

**Files:**
- Modify: `app/models.py`, `app/clustering.py`, `app/state.py`
- Create: `tests/test_state.py`, `tests/test_cells.py`

**Interfaces:**
- Produces:
  - `app.clustering.cell_key(lat: float, lng: float, cell_km: float) -> str`, using the snapping math from §6.4: `cell_deg = max(cell_km/111.0, 0.01)`, key `f"{round(lat/cell_deg)}:{round(lng/cell_deg)}"`. `_cluster_key` must call it: `f"{taxon_id}:{cell_key(...)}"`.
  - `app.models.SpeciesAssessment`, exactly the fields in §6.3, in that order, with `to_dict()`.
  - `Threat` gains trailing fields `quality_grade: str = ""` and `track: str = ""`.
  - `ObservationRecord` gains trailing fields `user_id: int = 0` and `quality_grade: str = ""`.
  - `ObservationStore(path: Optional[str] = None, retention_days: int = 56)`:
    - `.is_new_store: bool`: True iff no store file existed at construction.
    - `.add(records) -> List[ObservationRecord]` returns the newly added ones. **This changes the return type from int.**
    - `.is_seen(oid)`, `__len__`, `.records_for_taxon(taxon_id) -> List[ObservationRecord]`, `.all_records() -> List[ObservationRecord]`
    - `.prune()` drops records whose `window_ts` is older than `retention_days`. It never touches cell history or new_track.
    - `.get_baseline(tid) -> Optional[dict]` and `.set_baseline(tid, all_time_count: int, fetched_at: str, lookback_count: Optional[int] = None)`. The dict has keys `all_time_count, lookback_count, fetched_at`.
    - `.get_cell_history(tid) -> Dict[str, dict]` (each `{"first_seen": "YYYY-MM-DD", "seeded": bool}`) and `.record_cells(tid, cells: Dict[str, str], seeded: bool) -> None`. The latter adds only cells not already present.
    - `.get_last_alert(tid) -> Optional[dict]` and `.set_last_alert(tid, at: str, score: float, cells: List[str])`
    - `.new_track` property (get/set) `Dict[int, dict]`
    - `.save()`: atomic write as today. Mutators other than `add` don't save; the poller calls `save()` once per cycle.
  - JSON top-level keys: `records, baselines, cell_history, alerts, new_track`. Taxon-id dict keys are stored as strings and converted back to `int` on load. Old `cooldowns` data is read and discarded.

- [ ] **Step 1: Write failing tests**
  - `tests/test_cells.py::test_cell_key_matches_cluster_key`: `_cluster_key(5, 40.0, -82.9, 10)` equals `"5:" + cell_key(40.0, -82.9, 10)`. Also, two points 1 km apart share a key and two points 30 km apart don't.
  - `tests/test_state.py`:
    - `test_round_trip`: populate every structure, save, reload into a new store, and check everything is equal, including `int` keys.
    - `test_is_new_store`: true for a fresh path; after save, a new store on the same path is false.
    - `test_record_cells_keeps_first`: record `{"a": "2026-11-01"}` with `seeded=True`, then `{"a": "2026-11-10", "b": "2026-11-10"}` with `seeded=False`. Expect `a` = `{"first_seen": "2026-11-01", "seeded": True}` and `b` unseeded.
    - `test_prune_keeps_cell_history`: a record 60 days old is pruned, but its cell history and new_track remain.
    - `test_loads_old_format_store`: write `{"records": [<record dict without user_id/quality_grade>], "cooldowns": {"x": "..."}}`. It loads with one record, `user_id == 0`, `is_new_store is False`, and no exception.
    - `test_add_returns_only_new`: add the same record twice; the second call returns `[]`.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_cells.py tests/test_state.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement** the interfaces above in `clustering.py`, `models.py` and `state.py`. The store's `retention_days` replaces `window_days`.

- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests -v`. Expected: all PASS, including `test_clustering.py`.

- [ ] **Step 5: Commit** `feat(state): spread-history store, cell keys, SpeciesAssessment model`

---

### Task 4: Throttled iNaturalist client

**Files:**
- Modify: `app/inaturalist.py` (rewrite; delete `fetch_recent_observations`, `fetch_observations_for_area`, `_request_observations`)
- Create: `tests/test_inaturalist.py`, `tests/fixtures/inat.py` (fixture builders for raw API JSON)

**Interfaces:**
- Consumes: `Threat`, `ObservationRecord`.
- Produces:
  - `SpeciesCount(taxon_id: int, scientific_name: str, common_name: str, rank: str, ancestor_ids: List[int], recent_count: int)` (dataclass)
  - `class INatClient(transport: Optional[httpx.AsyncBaseTransport] = None, min_interval: float = 1.0, max_retries: int = 3, backoff_base: float = 2.0, sleep=asyncio.sleep, clock=time.monotonic)`
    - `async get_json(path: str, params: dict) -> dict`
    - `async fetch_introduced_species_counts(region: dict, d1: str) -> List[SpeciesCount]`: species_counts with `introduced=true, captive=false, d1, per_page=500`, paging `page=1..` until `total_results` is consumed.
    - `async fetch_counts_for_taxa(region: dict, taxon_ids: List[int], d1: Optional[str] = None) -> Dict[int, int]`: species_counts with `captive=false, taxon_id=<≤100 joined>`, `d1` only if given. Taxa absent from the response map to 0.
    - `async fetch_observations_for_taxa(region: dict, taxon_ids: List[int], d1: str, max_pages: int = 20) -> Tuple[List[Threat], List[ObservationRecord]]`: `/observations` with `captive=false, geo=true, d1, order_by=id, order=asc, per_page=200, id_above=<last id>`, per ≤100-id batch. If a batch hits `max_pages`, stop and print `[inat] WARNING page cap hit for batch starting <id>`. There is no cross-cycle cursor; that's decided.
    - `async fetch_total_observations(region: dict, d1: str, d2: str) -> int`: `/observations` with `captive=false, d1, d2, per_page=0` → `total_results`.
    - `async fetch_taxon(taxon_id: int) -> Optional[dict]`: `/taxa/<id>` → `results[0]` or `None` on 404/empty.
    - `async aclose()`
  - `parse_observation(obs: dict) -> Tuple[Threat, ObservationRecord]` (module-level). `Threat.taxon_name` is `preferred_common_name or name`. It fills `user_id` and `quality_grade`. The `window_ts` rule is unchanged.
  - `USER_AGENT` unchanged.

- [ ] **Step 1: Write failing tests**, using `httpx.MockTransport`, a fake `sleep` that records durations, and a fake `clock`:
  - `test_species_counts_paginates`: total 750 across two pages, giving 750 `SpeciesCount`s. Assert the request params include `introduced=true`, `captive=false`, `per_page=500`, `place_id=31`, and `page=2` on the second call.
  - `test_counts_for_taxa_batches_and_zero_fills`: 150 ids give 2 requests (100 + 50); missing ids map to 0; with `d1=None` there is no `d1` param.
  - `test_observations_id_above_paging`: three pages (200, 200, 7). The second request has `id_above=<max id of page 1>`, and the result has 407 records with `geo=true` in params.
  - `test_observation_page_cap(capsys)`: always-full pages and `max_pages=2` give exactly 2 requests, and the output contains `"page cap"`.
  - `test_throttle_spacing`: two calls with the clock not advancing mean the fake sleep was asked for about 1.0s before the second.
  - `test_retries_on_429_then_succeeds`: 429, 503, then 200 gives success, with sleeps of 2.0 and 4.0 (`backoff_base ** attempt`).
  - `test_retries_exhausted_raises`: 4× 500 raises `httpx.HTTPStatusError`.
  - `test_parse_observation_fields`: a fixture with `user.id=7, quality_grade="needs_id"` maps to the record and the threat. With `location=None`, lat/lng are None and nothing raises.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_inaturalist.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement.** One `httpx.AsyncClient` per `INatClient`. The throttle is an `asyncio.Lock` held around "wait until `last + min_interval`, then send". Region dicts are merged into params as-is.

- [ ] **Step 4: Run** the same command. Expected: PASS.

- [ ] **Step 5: Commit** `feat(inat): throttled client with introduced counts, batched taxa, id_above paging`

---

### Task 5: Classification and new-track graduation

**Files:**
- Create: `app/discovery.py`, `tests/test_discovery_classify.py`

**Interfaces:**
- Consumes: `SpeciesCount` (Task 4), `ThreatIndex`/`ThreatEntry` (Task 2), `Discovery` (Task 1).
- Produces (in `app/discovery.py`):
  - `ALLOWED_RANKS = {"species", "subspecies", "variety", "form", "hybrid", "complex"}`
  - `Classified(candidate: SpeciesCount, track: str, threat: Optional[ThreatEntry])` (dataclass; `track` is `"threat"` or `"new"`)
  - `classify(candidates: List[SpeciesCount], all_time_counts: Dict[int, int], threats: ThreatIndex, new_track: Dict[int, dict], rules: Discovery) -> List[Classified]`
  - `update_new_track(new_track: Dict[int, dict], classified: List[Classified], spread_by_taxon: Dict[int, bool], all_time_counts: Dict[int, int], now: datetime, rules: Discovery) -> Dict[int, dict]`. It returns a **new** dict and doesn't mutate its input. `spread_by_taxon[tid]` is `SpreadMetrics.shows_spread` from Task 6.

Rules (§6.2 Stage 3):
- Drop candidates whose rank isn't in `ALLOWED_RANKS`.
- Threat match (id or ancestor) gives `"threat"`.
- Otherwise, `"new"` if `all_time_counts[tid] <= novelty_max_records` or `tid in new_track`.
- Otherwise drop.
- Candidates **missing** from `all_time_counts` are dropped for this cycle (a baseline fetch failed).

`update_new_track`:
- Add each `"new"` taxon not already present, as `{"since": now_iso, "last_spread_at": now_iso}`.
- Set `last_spread_at = now_iso` where `spread_by_taxon` is true.
- Remove any entry with `now - last_spread_at > timedelta(days=graduation_quiet_days)`.
- Remove any entry whose taxon was classified `"threat"` this cycle.
- Entries for taxa that aren't candidates this cycle are kept and still age out.

- [ ] **Step 1: Write failing tests**
  - `test_threat_by_id_and_by_ancestor`
  - `test_new_by_count`: all-time 25 gives new, 26 gives dropped.
  - `test_new_by_membership_past_threshold`: all-time 500 and present in new_track gives new.
  - `test_genus_rank_dropped`: rank `"genus"` gives nothing.
  - `test_missing_baseline_dropped`
  - `test_threat_beats_new_track`: a taxon is both on the threat list and in new_track, all-time 3. It's classified threat, and `update_new_track` removes it.
  - `test_graduation`: an entry with `last_spread_at` 91 days ago and no spread is removed; at 89 days it's kept; at 91 days with spread true it's kept and its `last_spread_at` is now.
  - `test_update_does_not_mutate_input`

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_discovery_classify.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** in `app/discovery.py`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat(discovery): two-track classification and 90-day new-track graduation`

---

### Task 6: Spread metrics

**Files:**
- Modify: `app/discovery.py`
- Create: `tests/test_discovery_spread.py`

**Interfaces:**
- Consumes: `ObservationRecord`, `cell_key`, `cluster_records`, `Spread`, `AlertRules`, `Discovery`.
- Produces:
  - `WindowBounds(today: date, current_start: date, prior_start: date, lookback_start: date)` and `window_bounds(today: date, rules: Discovery) -> WindowBounds`, where `current_start = today - recent_window_days`, `prior_start = current_start - recent_window_days`, and `lookback_start = today - spread_lookback_days`.
  - `record_date(r: ObservationRecord) -> Optional[date]`: `observed_on`, else `created_at[:10]`, else None.
  - `cells_by_first_seen(records, cell_km: float) -> Dict[str, str]`: cell → earliest `record_date` ISO string. Skips records without coordinates or date.
  - `effort_ratio(current_total: int, prior_total: int) -> float` = `current_total / max(prior_total, 1)`
  - `SpreadMetrics` dataclass: `cells_current: Set[str], new_cells: Set[str], observers_current: int, observers_prior: int, observer_growth: float, has_cluster: bool, spread_score: float, recent_count: int, confirmed_count: int, unconfirmed_count: int, center_lat: Optional[float], center_lng: Optional[float], latest_observation_id: Optional[int]`, plus a property `shows_spread -> bool` (`bool(new_cells) or has_cluster or observer_growth > 1.0`).
  - `spread_metrics(records: List[ObservationRecord], cell_history: Dict[str, dict], bounds: WindowBounds, effort: float, spread: Spread, alert_rules: AlertRules) -> SpreadMetrics`

Definitions:
- "Current" means `record_date >= current_start`. "Prior" means `prior_start <= d < current_start`.
- `new_cells` = cells in `cells_current` whose history entry exists, isn't `seeded`, and has `first_seen >= current_start`.
- Observers are counted by distinct `user_id`, ignoring 0.
- `observer_growth = (obs_cur / max(obs_prior, 1)) / max(effort, 0.1)`.
- `spread_score = w_new*len(new_cells) + w_obs*(log2(g) if g > 1 else 0) + w_cl*(1 if has_cluster else 0)`.
- `has_cluster` comes from `cluster_records(current_records, radius_km=alert_rules.cluster_radius_km, min_occurrences=alert_rules.min_occurrences, window_days=alert_rules.window_days, taxon_name_fn=lambda _t: "")`.
- `confirmed_count` counts current records with `quality_grade == "research"`; `unconfirmed_count` is the rest of the current records.
- The center is the mean lat/lng of current records with coordinates.
- `latest_observation_id` is the max current id.

- [ ] **Step 1: Write failing tests**, with `today = date(2026, 11, 16)` and default rules:
  - `test_window_bounds`: current_start 2026-11-02, prior_start 2026-10-19, lookback_start 2026-09-21.
  - `test_new_cells_unseeded_in_window_only`: cell A history `first_seen` 2026-11-10 unseeded; cell B 2026-11-10 `seeded=True`; cell C 2026-10-01 unseeded. With current sightings in A, B and C, `new_cells == {A}`.
  - `test_score_formula`: 2 new cells, observers 6 current vs 2 prior, effort 1.5 (growth 2.0, so the log2 term is 1.0), no cluster. Score is `2*1.0 + 2.0*1.0 + 0` = 4.0.
  - `test_effort_normalization_suppresses_growth`: observers 4 vs 2 with effort 2.0 gives growth 1.0, a score term of 0, and `shows_spread` False when there are no cells or cluster.
  - `test_cluster_detected`: 3 current records within 2 km gives `has_cluster` and +1.0.
  - `test_records_without_coords_are_ignored`: a record with lat None isn't in cells or clusters but is counted in `recent_count`.
  - `test_confirmed_counts_and_center`

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_discovery_spread.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** in `app/discovery.py`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat(discovery): effort-normalized spread metrics`

---

### Task 7: Priority, reasons, ranking, re-alert suppression

**Files:**
- Modify: `app/discovery.py`
- Create: `tests/test_discovery_priority.py`

**Interfaces:**
- Consumes: `Classified`, `SpreadMetrics`, `SpeciesAssessment`, `Spread`.
- Produces:
  - `decide(c: Classified, m: SpreadMetrics, all_time_count: int, lookback_count: Optional[int], area_name: str, now_iso: str, spread: Spread) -> SpeciesAssessment`
  - `rank(assessments: List[SpeciesAssessment]) -> List[SpeciesAssessment]`: sorted by (priority != "ALERT", -spread_score, -recent_count).
  - `should_alert(a: SpeciesAssessment, cells_current: Set[str], last_alert: Optional[dict], now: datetime, cooldown_hours: float) -> bool`

Priority rules (§6.2 Stage 7):
- First arrival: track `"new"`, `lookback_count is not None`, and `all_time_count <= lookback_count`. This gives ALERT.
- Otherwise `spread_score >= alert_threshold` gives ALERT.
- Otherwise WATCH.

Reason copy (exact):
- Parts, in order, joined with `"; "`, first letter capitalized:
  - `f"first record in {area_name}"` if first arrival
  - `f"spread into {n} new area"` / `"... new areas"` (n ≥ 1)
  - `f"observers up {g:.1f}x"` if g > 1
  - `"clustered sightings"` if has_cluster
- If there are no parts, the reason is `"No recent spread"`.
- If `confirmed_count == 0` and `recent_count > 0`, append `" (UNCONFIRMED ID)"`.
- `threat_source` is `c.threat.source` for threats, `""` otherwise.
- `latest_observation_url` is `https://www.inaturalist.org/observations/<id>`, or `""`.

`should_alert`:
- Returns False unless the priority is ALERT.
- Returns True if `last_alert` is None.
- Returns True if `cells_current - set(last_alert["cells"])` is non-empty.
- Returns True if `now - at >= cooldown` and `spread_score > last_alert["score"]`.
- Otherwise returns False.

- [ ] **Step 1: Write failing tests**
  - `test_first_arrival_alerts`: new track, all-time 3, lookback 3, score 0. Result is ALERT with reason `"First record in Ohio (UNCONFIRMED ID)"` when confirmed is 0.
  - `test_first_arrival_needs_lookback_count`: lookback None and score 0 gives WATCH.
  - `test_first_arrival_not_for_threats`: a threat with all-time 3 / lookback 3 and score 0 gives WATCH.
  - `test_threshold_both_tracks`: score 2.0 gives ALERT, 1.99 gives WATCH, for each track.
  - `test_reason_copy`: 2 new cells, growth 3.14, cluster gives `"Spread into 2 new areas; observers up 3.1x; clustered sightings"`. 1 cell gives `"...1 new area"`.
  - `test_rank_order`
  - `test_should_alert_matrix`, one assert per case: WATCH gives False; never alerted gives True; same cells within cooldown gives False; a new cell within cooldown gives True; expired with a higher score gives True; expired with an equal score gives False.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_discovery_priority.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** in `app/discovery.py`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat(discovery): priority table, reason text, ranking, re-alert rules`

---

### Task 8: Poller orchestration and notifiers

**Files:**
- Modify: `app/poller.py` (rewrite), `app/notifiers.py`
- Create: `tests/test_poller.py`, `tests/fakes.py` (`FakeClient` implementing the `INatClient` fetch methods from canned data, plus `RecordingNotifier`)

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `Notifier` protocol: `async notify_sighting(Threat)`, `async notify_alert(SpeciesAssessment)`, `async notify_assessments(List[SpeciesAssessment])`.
    - `ConsoleNotifier` prints `[sighting] …`, `[ALERT] <common name> — <reason>`, and `[assessments] N threat / M new / K alert`.
    - `SSEBroadcaster` emits SSE events `sighting`, `alert`, and `assessments` with payload `{"assessments": [..dicts..], "assessed_at": iso}`.
    - `EmailNotifier` sends only on `notify_alert`. Subject: `[Invasive species ALERT] {common_name or scientific_name} — {reason}`. The body includes the track, score, recent/all-time counts, a confirmed/unconfirmed line, `threat_source` if set, the latest observation URL, and a Google Maps link from the center. `notify_cluster` is removed everywhere.
  - `Poller(cfg: Config, store: ObservationStore, notifiers: List[Notifier], client, threats: ThreatIndex, now_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc))`
    - `async run_cycle() -> None`: one full cycle.
    - `start()`, `async stop()`
    - `async _dispatch_alert(a: SpeciesAssessment)`
    - `async _stream_sighting(t: Threat)`
    - State: `last_poll_at`, `last_poll_error`, `total_alerts`, `total_sightings`, `recent_sightings: List[dict]` (≤50), `recent_alerts: List[dict]` (≤50), `assessments: List[SpeciesAssessment]` (latest ranked, replaced only on a successful cycle), `bounds: Optional[WindowBounds]`.
  - At the start of `_run`, before the first cycle, the poller calls `validate_threat_list(threats, client.fetch_taxon)` once.

`run_cycle` order (§6.2), with `region = {"place_id": cfg.place_id}`, `cold = store.is_new_store` on the first cycle and False afterwards:
1. Stage 1: `fetch_introduced_species_counts(region, current_start)`.
2. Stage 2: for candidate ids with no baseline or `fetched_at` older than `baseline_refresh_hours`, call `fetch_counts_for_taxa(region, ids)` and set baselines.
3. Stage 3: classify, using the store's `new_track`.
4. For "new" ids, call `fetch_counts_for_taxa(region, ids)` and `fetch_counts_for_taxa(region, ids, d1=lookback_start)`, and update baselines including `lookback_count`. This happens every cycle.
5. Stage 4: `fetch_observations_for_taxa(region, tracked_ids, lookback_start)`, then `store.add(records)`. Each added record whose `Threat` gets `.track` set is streamed via `_stream_sighting`, unless `cold`.
6. Stage 5: `fetch_total_observations` for [current_start, today] and [prior_start, current_start − 1 day], then `effort_ratio`.
7. Stage 6: per tracked taxon, `store.record_cells(tid, cells_by_first_seen(records, cfg.spread.cell_km), seeded=cold)`, then `spread_metrics`.
8. `store.new_track = update_new_track(...)`. Then `decide` for each, and `rank`.
9. Stage 8: for each assessment where `should_alert` is true, call `store.set_last_alert(...)` then `_dispatch_alert`.
10. `notify_assessments(ranked)` to all notifiers, then `store.prune()`, then `store.save()`.

Any exception from the client sets `last_poll_error = f"{type(e).__name__}: {e}"`. In that case the cycle doesn't replace `assessments`, doesn't dispatch, and returns without raising. A successful cycle sets `last_poll_error = None`. Notifier exceptions are caught per notifier, as today.

- [ ] **Step 1: Write failing tests** (all via `asyncio.run`, a `FakeClient`, `tmp_path` stores, and a fixed `now_fn` of 2026-11-16T12:00Z):
  - `test_cold_start_no_spread_alerts_no_sightings`: lanternfly (threat) with records in 3 cells inside the current window, cold store. No sightings are streamed, the lanternfly assessment has `new_cells == 0` (WATCH), and its cells are stored as `seeded`.
  - `test_established_species_excluded`: honey bee (all-time 11510, not a threat) is absent from `poller.assessments`, with no observations fetched for it (assert `FakeClient` saw no 47219 in `fetch_observations_for_taxa`).
  - `test_first_arrival_alert_dispatched_once`: a new species with all-time 2 / lookback 2 on a warm store. First cycle: one `notify_alert`. Second identical cycle: zero.
  - `test_spread_into_new_cell_realerts`: after an alert, a later cycle adds a sighting in a new cell inside the window. It alerts again despite the cooldown.
  - `test_sightings_streamed_on_warm_cycle`: the second cycle's new records are streamed with `track` set.
  - `test_cycle_api_failure_keeps_previous_assessments`: cycle 1 OK; cycle 2 has `FakeClient` raise `httpx.HTTPStatusError`. `assessments` is unchanged, `last_poll_error` starts with `"HTTPStatusError"`, and the store file is still loadable.
  - `test_assessments_broadcast_each_cycle`: `RecordingNotifier` received `notify_assessments` once per successful cycle.
  - `test_email_subject_format`: build an `EmailNotifier`, monkeypatch `_send_sync` to capture the message, and assert the subject equals `"[Invasive species ALERT] Spotted Lanternfly — Spread into 2 new areas"`.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_poller.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `poller.py` and `notifiers.py` per the interfaces. `_run` keeps today's loop shape: cycle, then wait `poll_interval_seconds`, or stop.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests -v`. Expected: all PASS.
- [ ] **Step 5: Commit** `feat(poller): introduced-species discovery cycle with spread-based alerts`

---

### Task 9: Nearby filter (pure)

**Files:**
- Create: `app/nearby.py`, `tests/test_nearby.py`

**Interfaces:**
- Consumes: `SpeciesAssessment`, `ObservationRecord`, `geo.within_radius_miles`, `discovery.record_date`.
- Produces: `filter_near(assessments: List[SpeciesAssessment], records_by_taxon: Callable[[int], List[ObservationRecord]], center_lat: float, center_lng: float, radius_mi: float, current_start: date) -> List[dict]`. It returns each matching assessment's `to_dict()` plus `"nearby_count": int`, in the input (ranked) order. Taxa with `nearby_count == 0` are omitted.

- [ ] **Step 1: Write failing tests**
  - `test_only_taxa_with_current_sightings_in_radius`: a Columbus center (39.99226, -82.99188), 50 mi. Taxon A has 2 current records in Columbus and 1 in Cleveland, giving `nearby_count` 2. Taxon B has only Cleveland records and is omitted. Taxon C has a Columbus record dated before `current_start` and is omitted.
  - `test_preserves_rank_order`
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_nearby.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `app/nearby.py`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat(nearby): town/radius filter over ranked assessments`

---

### Task 10: Web app wiring, page, and endpoints

**Files:**
- Create: `app/page.html` (the page moves out of the Python string), `tests/test_web.py`
- Modify: `app/main.py`, `smoke_test.py`

**Interfaces:**
- Consumes: `Poller`, `INatClient`, `load_threat_list`, `filter_near`, `geo.find_town`/`search_towns`.
- Produces endpoints:
  - `GET /`: serves `app/page.html`, read once at import.
  - `GET /api/towns`: unchanged.
  - `GET /api/results?town=&state=&radius_mi=`:
    - With no town, it uses `cfg.default_town` and `cfg.default_state`.
    - `radius_mi` is clamped to [1, 500] and defaults to `cfg.default_radius_mi`.
    - Town resolution is the same as today. An unknown town gives 404 with `"error": "Unknown town: '<town>'"`.
    - Response: `{"center", "radius_mi", "assessments": filter_near(...), "counts": {"threat": n, "new": n, "alert": n}, "error": None}`.
    - If `filter_near` returns `[]` **and** no record in `store.all_records()` (any date) lies within the radius, the response is 200 with `"error": f"Outside the monitored area ({cfg.area_name})"`. Otherwise an empty list just means nothing current nearby, and `error` is `None`.
    - It makes **no** network calls.
    - The `since`/`until` params, `EARLIEST_DATA_DATE`, and the date logic are deleted.
  - `GET /healthz`: keeps `status, last_poll_at, last_poll_error, total_alerts, total_sightings, observations_in_window` (= `len(store)`), and `connected_clients`. Adds `"place_id"`, `"threat_list_size"`, `"tracks": {"threat": n, "new": n}`, and `"alerting_now": n` (count of ALERT in `poller.assessments`).
  - `GET /test-alert`: dispatches a synthetic `SpeciesAssessment` (track `"threat"`, priority ALERT, common name `"TEST — Spotted Lanternfly (synthetic alert)"`, Columbus coords) via `poller._dispatch_alert`.
  - `GET /test-sighting`: as today, with the new `Threat` fields.
  - `GET /stream` bootstrap order: `status`, then one `assessments` event (the current ranked list), then recent `alert`s, then recent `sighting`s. Heartbeat unchanged.
  - The startup log line becomes `[startup] watching {area_name} (place {place_id}): introduced species, {N} known threats, every {poll}s`.
- Page (`app/page.html`), layout per the §6.8 sketch:
  - Header/status line: `#status`, showing area, last check, alert count and watching count.
  - Settings: `#town-input` + `#town-results` autocomplete (keep the existing JS behavior), `#radius-input`, `#clear-filters`. Pre-fill Columbus, OH / 50. **Remove** `#from-date` and `#search-clusters`; changes refetch `/api/results` automatically (debounce 300ms).
  - `#threats` and `#new-species` lists. Each row has a `[ALERT]` (red, existing `.cluster` styling) or `[watch]` (grey) badge, then the name, then the reason. A second line shows `score X.X · R recent (N near you) / A all-time · C confirmed / U unconfirmed`, plus a link to the latest observation. An "UNCONFIRMED ID" reason renders in amber.
  - `#log` keeps the grey sighting feed.
  - On an SSE `assessments` event, refetch `/api/results` for the current town/radius and re-render both lists. On an `alert` event, flash that row.
  - Escape all API text (keep the existing `escapeHtml`).

- [ ] **Step 1: Write failing tests** in `tests/test_web.py`. Use FastAPI `TestClient` with `m.poller.start`/`stop` neutralized as in `smoke_test.py`. Seed `m.poller.assessments` and `m.store` directly. Monkeypatch `m.poller.client` with an object whose methods raise, to prove there are no network calls.
  - `test_results_default_columbus`: `GET /api/results` gives `center.city == "Columbus"`, with seeded Columbus taxa returned and `nearby_count` set.
  - `test_results_unknown_town_404`
  - `test_results_outside_area`: `town=Denver&state=CO` gives 200 with an `"Outside the monitored area (Ohio, USA)"` error.
  - `test_results_no_since_param_effect`: `?since=2008-01-01` is ignored (same body as without it).
  - `test_healthz_fields`
  - `test_test_alert_dispatches`: the response has `dispatched: true`, and `poller.recent_alerts[-1]["priority"] == "ALERT"`.
  - `test_page_has_no_date_picker`: the `GET /` body contains `id="threats"` and `id="new-species"`, and doesn't contain `from-date`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_web.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the `main.py` wiring:
  - module singletons `cfg`, `threats = load_threat_list(cfg.threat_list_path, cfg.legacy_taxa)`, `store = ObservationStore(retention_days=cfg.discovery.spread_lookback_days)`, `client = INatClient()`, and `poller = Poller(...)`.
  - `lifespan` closes `client`.
- [ ] **Step 4: Implement** `app/page.html`, and update `smoke_test.py` to seed `recent_alerts` and assert that the SSE bootstrap contains `event: assessments` and `event: alert`.
- [ ] **Step 5: Run** `.venv/bin/python -m pytest tests -v && .venv/bin/python smoke_test.py`. Expected: all PASS.
- [ ] **Step 6: Manual check:** run `.venv/bin/uvicorn app.main:app --port 8000` and open `/`. Hit `/test-alert` and confirm a red row appears under Known threats. Change the town to "Cleveland, OH" and confirm the lists refetch.
- [ ] **Step 7: Commit** `feat(web): ranked threat/new-species page and filtered /api/results`

---

### Task 11: Live check script and README

**Files:**
- Create: `scripts/live_check.py`
- Modify: `README.md`

**Interfaces:**
- Consumes: `load_config`, `INatClient`, `Poller`, `ObservationStore`, `load_threat_list`.

- [ ] **Step 1: Write `scripts/live_check.py`.**
  - It runs **one** `run_cycle()` against the real API, with a temp-file store (cold start) and only `ConsoleNotifier`. Then it prints the ranked assessments as one line each: `[TRACK] [PRIORITY] scientific name — reason — score`.
  - It exits non-zero unless:
    - (a) `Lycorma delicatula` is present with track `threat`;
    - (b) none of `Apis mellifera`, `Taraxacum officinale` or `Passer domesticus` are present;
    - (c) there are no ALERTs whose reason contains "new area", since a cold start must give zero new cells.
  - Run it with `.venv/bin/python -m scripts.live_check` (add `scripts/__init__.py`).
- [ ] **Step 2: Run it.** Expected: exit 0, with a printed list containing lanternfly under threat and no honey bee, dandelion or house sparrow. It takes roughly 30–90s because of throttling. If it fails, fix the cause; don't loosen the checks.
- [ ] **Step 3: Rewrite README "How it works" and "Alerting rules"** to describe:
  - the introduced=true pull;
  - the two tracks;
  - the spread score, with its formula and the config knobs;
  - first-arrival alerts;
  - the 90-day graduation;
  - re-alert rules;
  - the Columbus filtered view;
  - `threat_list.yaml` (how to add an entry and verify its id);
  - the dev setup (`pip install -r requirements-dev.txt`, `python -m pytest`);
  - the live check.
  Link the spec. Remove references to `taxa:`, the bounding box and the "since" date.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests -v`. Expected: all PASS.
- [ ] **Step 5: Commit** `docs: README for discovery pipeline; add live API check`
- [ ] **Step 6: Push the new branch:** `git push -u origin feature/introduced-species-discovery`. Do this only after the user confirms. Never push to `main`.
