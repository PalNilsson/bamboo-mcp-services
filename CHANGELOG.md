# Changelog

All notable changes to this project will be documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
This project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added

#### Container image (S-12 – S-24)

`Dockerfile`, `.dockerignore`, `docker/build.sh`, `README-container.md`.  One
image runs every agent under `bamboo-supervisor`: `python:3.12-slim-bookworm`,
a venv, the CPU build of torch, `tini -s` as PID 1, and any UID in group 0.
Paths are the same as on aipanda033, so the reference configuration is used
unchanged.  The image installs exactly the runtime lock, `--no-deps`, then runs
`pip check`.  It carries the embedding model, bit-identical to the snapshot
that built the store, and checks it at build time.  The image has a
`HEALTHCHECK`, records its provenance in `/opt/bamboo/build-info.json` and its
labels, and `build.sh` always builds linux/amd64, including on an Apple
Silicon Mac.  The README covers Stage A (the image on aipanda033 with bind
mounts) and the constraints Stage B (Kubernetes) must meet.

#### Runtime lock (S-21)

`requirements/runtime-py312.txt` pins all 120 packages the installed project
needs at run time, at the versions running on aipanda033.  It contains no
development tools and no CUDA packages.  `scripts/make_runtime_lock.py`
generates it from a `pip freeze`.  It resolves the wheel's dependency
closure for Linux x86_64 / CPython 3.12 under those versions, so the result
does not depend on the machine running the script, and regenerating from the
same freeze reproduces the file byte for byte.  `pyproject.toml` and
`requirements.txt` now allow only `duckdb>=1.5,<1.6` and `chromadb>=1.5,<1.6`
(previously `>=0.10` and `>=0.4.0`, against latest releases of 2.0.0 and
1.5.9).  Both write files bamboo-mcp reads, and bamboo-mcp runs 1.5.3 and 1.5.9.

#### Supervisor heartbeat; `--status` reports on the running supervisor (S-18)

The supervisor rewrites `--heartbeat-file` (default
`supervisor-heartbeat.json`) atomically after every tick, with its health
report.  A clean stop writes a final heartbeat in state `stopped`.
`bamboo-supervisor --status` now reads that file and exits 0 when it is at
most `--max-age` seconds old (default 120) and the supervisor is `running`,
and 1 otherwise.  It reads no config and writes no log, so it can serve as a
liveness probe.  Agent states are reported but never fail the check.  The
supervisor restarts agents itself.

#### `scripts/fetch_model.py`, `scripts/check_embedding_model.py` (S-15)

`fetch_model.py` downloads exactly the files in a `sha256sum` manifest from
the Hugging Face Hub, at a 40-character commit hash (never a branch).  It then
fails on any missing, extra or changed file.  `check_embedding_model.py`
loads a model directory offline.  It fails unless `modules.json` is present,
the module chain is Transformer → Pooling → Normalize, and a probe sentence
embeds to `(1, 384)` with unit norm.

#### `common/fs.py`: atomic file writes (S-7)

`atomic_write_text()` and `atomic_copy()` write to `.<name>.<random>.tmp` in the
destination directory, `fsync`, then `os.replace` — a reader sees the old file
or the new one, never a partial one.  Existing permissions are kept; new files
get the mode `open()` would give rather than `mkstemp`'s 0600.  `copy2`
metadata (mtime) is preserved.  `is_hidden_name()` tests the final component.

#### Retention for `jobs.duckdb` (S-4)

`bigpanda_jobs.retention_days`: at the start of every cycle, delete rows whose
`_fetched_utc` is older than that from `jobs`, `selectionsummary` and
`errors_by_count`, in one transaction.  Default `0` (off) in code; the bundled
`ingestion-agent.yaml` sets `7`.  Deployments with their own YAML must add the
key.  A failed purge is logged and does not stop the cycle.

#### `scripts/compact_duckdb.py`

DuckDB reuses space freed by deletes and shrinks the file only when the free
space is at its end — emptying a table does that (1.5 GB → 18.8 MiB on
aipanda033), routine purges do not.  The script
copies a stopped database into a new file, checks the row count of every
table, and prints the `mv` commands to swap them.  It never modifies or
replaces the source.

#### `common/storage/duckdb_store.py`: lock-aware short-lived connections

`short_lived_connection()`, `connect_with_retry()` and `is_lock_conflict()`.
`is_lock_conflict()` matches DuckDB's message text ("could not set lock on
file"), not the word "lock", because the message includes the file path.

#### `tests/test_duckdb_cross_process.py` (S-6)

Every lock assertion runs the other side in a real subprocess: DuckDB's lock
is per process, so an in-process second connection shares the lock instead of
conflicting, and no mock could have caught the defect above.  28 tests,
covering the helpers, both agents, retention and the compaction script.


#### `core-reaper` — report-only core-dump workspace reaper

**Problem:** `atlas.core_dump_analysis` in Bamboo MCP downloads PanDA job core
dumps — routinely 1 GB each — and never deletes anything.  That no-delete rule
is deliberate in that codebase, so the only thing between an unattended
deployment and a full `/tmp` is `check_quota()`, which *refuses new work*
rather than freeing space.  When it trips, core-dump analysis stops working
until someone clears the directory by hand.  Reaping is a separate concern and
belongs here.

**This first version removes nothing.**  It reports what it *could* have
removed and exits.  The reasoning: the first release runs against a production
directory holding gigabytes of someone's investigation, and a wrong path in a
deletion loop there is unrecoverable.  So rather than a `--dry-run` default,
the module contains no deletion code at all — no `shutil.rmtree`, no
`os.remove`/`unlink`/`rmdir`, no `subprocess`, no writable `open()`, and
`os.open` only with `O_RDONLY`.  There is no `--apply` flag to fumble.

**New files:**

- `src/bamboo_mcp_services/agents/core_reaper_agent/agent.py` — `CoreReaperAgent`
  (an ordinary `Agent` subclass), `CoreReaperConfig`, manifest parsing, slot
  reading, classification, and the path guard.
- `src/bamboo_mcp_services/agents/core_reaper_agent/cli.py` — `bamboo-core-reaper`.
- `src/bamboo_mcp_services/resources/config/core-reaper-agent.yaml` — defaults.
- `tests/agents/core_reaper_agent/test_core_reaper_agent.py` — 116 tests.
- `README-core_reaper.md` — full documentation.

**Safety model — four rules, checked independently:** terminal `state`
(`complete`/`failed`), age past the retention threshold, not the current
`.busy.lock` holder, and `worker_pid` null or not alive.  Rules 1 and 4 are not
interchangeable: a stale manifest can show a non-terminal state with a dead
PID, and Bamboo MCP's own `reconcile_state` owns that case.  Worker liveness is
`/proc/<pid>` existence — no signal is ever sent, matching Bamboo MCP's rule
for the same directory.

**Path guard:** `assert_reclaimable_path()` is the single choke point, and
every *reported* candidate already passes through it, so it is exercised
against real production layouts before it ever gates a deletion.  Checks: a
hardcoded `/tmp/bamboo` allowlist (no flag or environment variable widens it),
strict containment under the configured root, no symlink in any component below
the root, forbidden and implausibly shallow targets, name shape (`job-<digits>`
or `<job-N>/job`), same filesystem as the root, and reserved filenames.  A root
outside the allowlist still produces a usage report but refuses every
candidate, with an explicit ERROR naming the allowlist.

**No-deletion invariant is enforced by tests, not convention:**
`TestNoDeletionInvariant` parses the module's own AST and fails on any
destructive call, `shutil`/`subprocess` import, writable `open()`, or non-
`O_RDONLY` `os.open`; a companion test asserts that a full sweep leaves the
tree byte-for-byte identical.

**Reclaim modes:** prune (report `<workspace>/job` only — it holds essentially
all the bytes, while the manifest, `evidence.json`, `gdb_raw.txt` and
`worker.log` are kilobytes and the entire diagnostic record) is the default;
purge (whole workspace) is opt-in, with an optional escalation for old `failed`
runs.  Workspaces with no manifest are ambiguous and get a longer threshold and
their own `orphan-no-manifest` reason code.

**Quota pressure:** above `pressure_pct` of `BAMBOO_CORE_ANALYSIS_QUOTA_BYTES`,
a second pass reports age-blocked workspaces oldest-first until projected usage
falls below `target_pct`.  Pressure relaxes the age rule and nothing else, and
`min_age_floor_hours` keeps it away from a run that just finished.

**Defaults are deliberately aggressive** — 1 h retention, 24 h for
manifest-less workspaces — because several people analysing 1 GB core dumps on
a shared node fill a disk quickly.  Since nothing is deleted, the setting only
controls visibility.

**Supervisor:** registered in `supervisor-agent.yaml` as a `scheduled` one-shot
every hour, and in `pyproject.toml` as `bamboo-core-reaper`.

**Exit codes:** 0 clean, 1 sweep errors, 2 usage error, 3 usage above the
pressure threshold with reclaimable space found — the actionable signal while
the script is report-only.

#### `RUNBOOK-container.md`

How to operate the image on aipanda033: check status and logs, start, stop
and restart, change the configuration, update to a new image after a code
change (build, smoke test, switch, push, clean up), roll back, run one script
by hand, check the vector store, and fix common problems.  All commands are
complete as written.

### Changed

#### Less output: a log file gets INFO, the console gets WARNING (S-33)

Under the supervisor every script's console output lands in one stream (the
terminal, or `docker logs`), and each script also writes its own rotating
file, so every line was stored twice and warnings were buried.

- **One logging setup (S-33.5).**  `common/cli.py` has `configure_logging()`,
  which replaces seven private copies.  When a script logs to a file, the file
  keeps `--log-level` and the console shows WARNING and above.  Without a
  file, or when the file cannot be opened, the console keeps `--log-level`.
  Every script has a new `--console-level` that overrides this.  The
  supervisor keeps INFO on the console, since its start, exit and restart
  lines are the useful timeline in `docker logs`.  document-monitor gains
  `--log-level`.
- **Ingestion (S-33.1 – S-33.3).**  A failed queue is one WARNING line: the
  HTTP status and BigPanDA's own message (`HTTP 401 (No token provided)`), or
  the exception type and message, with the traceback at DEBUG.  Each cycle
  ends with one line such as `cycle complete in 712s: ok=230 failed=6
  (HTTP 503: 4, Timeout: 2)`, at INFO when clean and WARNING otherwise.  After
  5 consecutive 401 or 403 responses the cycle stops with one ERROR line
  saying the token is missing or invalid; the next cycle tries again.  This
  replaces 236 failing requests, each with a traceback, over about 12
  minutes.  The queue list in the configuration, "fetcher enabled" and
  cycle-start lines is a count at INFO and the full list at DEBUG.
- **document-monitor (S-33.4).**  "New file detected", "File changed,
  re-ingesting" and "Processed file" are DEBUG.  The cycle summary, slot
  swaps and "File removed" stay at INFO.  Its log format now uses the shared
  one, which also fixes the missing separator between the logger name and
  the message on WARNING lines.

#### Supervisor dependency waits no longer block the loop (finding 6)

`depends_on_file` used to be waited for with `time.sleep` inside the supervisor
loop, for up to `depends_timeout_s`.  Meanwhile no daemon was polled or
restarted and no scheduled run was dispatched or reaped.  The wait is now a
`DependencyWait` checked once per tick.  A daemon still waits only before its
first launch, and a scheduled agent before each run while the file is missing.
The health report names the file under `waiting_for`.  An agent now starts up
to `health_poll_interval_s` after its file appears (previously 2 s).  `--once`
keeps the old semantics.  It waits for dependent daemons before the settle
period, and for dependent scheduled runs before reporting, without re-running
an agent that is due again.  The bundled `supervisor-agent.yaml` no longer
makes ingestion wait for `cric.duckdb`.  Ingestion reads the CVMFS JSON
itself, so that dependency was never real.

#### `bamboo-supervisor --once` is a pass/fail smoke test

New `--once-settle-s` option (default 15).  Exit status 1 when a daemon is not
running after the settle time or a scheduled run exits non-zero.  Daemon state
in the health report gains `consecutive_fast_failures`.

#### `DuckDBStore` can be closed and used as a context manager

`close()` checkpoints and closes (idempotent); `with DuckDBStore(path) as s:`
closes on exit.  A file path that another process holds is retried briefly.

#### Ingestion README: corrected the Python query example

It called `apply_schema()` on a read-only connection, which DuckDB rejects
(`Cannot execute statement of type "CREATE" … read-only`).


#### User-facing documentation no longer calls scripts "agents"

**Rationale:** "agent" carries an unhelpful connotation for readers of the
public documentation, where these are simply scripts that run on a schedule.
The internal vocabulary is unchanged: the `Agent` ABC, the `agents/` package,
class names, `CLAUDE.md`, `AGENTS.md` and `CONTRIBUTING.md` all keep the term.

All prose in `README*.md` now says **script** (or **services** for the
collection).  Identifiers are untouched wherever they appear —
`supervisor-agent.yaml`, its `agents:` key, `cric-agent.log`, config filenames,
package paths, CLI entry points and class names all keep their names, including
inside README prose.  Per-file README *filenames* are unchanged in this
changeset and remain to be renamed separately.

**Known pre-existing issue, not fixed here:** `README.md` links to
`README-supervisor-agent.md`, but the file on disk is `README_supervisor_agent.md`
(underscore).  Worth correcting as part of the rename.


### Fixed

#### document-monitor: a stop during `--once` ended in a traceback and exit 1 (S-32)

Found in the container smoke test.  The SIGTERM handler stops every watch
pair's agent while one of them is mid-cycle, but the `--once` loop went on
to call `tick()` on the next agent, now stopped, which raised `RuntimeError`.
An orderly stop by the supervisor or `docker stop` was therefore reported as a
failed run.  The `--once` loop now skips agents that are no longer running and
logs each one, as the daemon loop already did.  No data was at risk: a cycle
cut short never promotes its slot (S-11).

#### The wheel ships the bundled configs and the dashboard page (S-22)

`pyproject.toml` declared no package data, so a non-editable install (the
container image) had none of `resources/config/*` and no
`dashboard_agent/static/index.html`; only editable installs, which read the
source tree, worked.  `[tool.setuptools.package-data]` now lists them, and
`tests/test_packaging.py` builds a wheel from a copy of the project and fails
for any non-Python file under the package that the wheel lacks.

#### core-reaper: the liveness rule needs a shared PID namespace (S-23)

Documentation only.  Rule 4 looks up `/proc/<worker_pid>` in the reaper's own
PID namespace.  From a separate container a *live* Bamboo MCP worker reads as
dead — the opposite of the old claim that PID reuse could only make the reaper
more conservative.  The module docstring and README now state the deployment
invariant: `--pid=host` with Docker, `shareProcessNamespace: true` in
Kubernetes.  The reaper still removes nothing.

#### document-monitor: an incremental cycle replaced the collection with the changed files only (S-11)

**Problem:** every cycle deleted and recreated the idle slot, wrote only the
new and changed files into it, and promoted it.  Unchanged files were never
carried over, so after one file changed the live collection held that file and
nothing else — and the checkpoint still listed the rest as ingested, so they
were never re-embedded.  Reproduced with the real agent: three files, one
changed, live slot left with one.  A full first run is unaffected (every file
is new), which is why the existing store looked healthy; the first run after
any github-sync update would have triggered it.  The README already described
the intended behaviour ("all other files' chunks").

Two related problems made a correct completeness check impossible:

- **The checkpoint was written before the swap**, file by file.  A cycle that
  died between embedding and swap — a supervisor `run_timeout_s` kill, a
  crash, a failed swap — left the checkpoint claiming versions the live slot
  did not hold.  New files were then never ingested and changed files stayed
  stale.  This is a possible, unconfirmed cause of the 42 checkpointed files missing from the
  old aipanda033 store.
- **Removed files never triggered a cycle** and were never removed from the
  checkpoint.

**Fix:**

- **S-11.1** Unchanged files are carried over from the live slot by copying
  their stored records (`ChromaWrapper.copy_files`): ids, vectors, text and
  metadata, so nothing is re-embedded.  Only the version the checkpoint
  records is copied.
- **S-11.2** A deleted file, or one that no longer yields text, triggers a
  cycle on its own, is not carried, and its checkpoint entry is removed.  A
  file that cannot be read this cycle is carried, not dropped.
- **S-11.3** Before the swap the idle slot is read back
  (`ChromaWrapper.file_versions`) and must hold exactly the expected files, at
  the expected content hash, with the expected chunk count.  If not, it is
  discarded, the live slot keeps serving, and the error names the files.  A
  changed file whose embedding fails keeps its previous version.  A cycle that
  would leave the collection empty does not swap.
- **S-11.5** The checkpoint is written once per cycle, after the swap
  (`CheckpointStore.apply`).  `_ingest_file` returns the snapshot instead of
  writing it.
- **S-11.6** A file the checkpoint lists but the live slot does not hold at
  that version is re-embedded rather than carried, so a store left
  inconsistent by an earlier version repairs itself on its next cycle.

**Tests (S-11.4):** `test_document_monitor_incremental.py`, 17 tests against
real ChromaDB with one agent per cycle, as `--once` under the supervisor
runs it.  10 fail against the previous code.  14 mutants of the safeguards
above are each killed.  `test_tick_impl_deletes_and_creates_idle_slot_once_per_cycle`
now tells its mock what the slots contain; its assertions are unchanged.

#### Three tests depended on the wall clock (S-9; tests only)

- **`test_config_file_values_are_used` (core-reaper) failed from 2026-08-28.**
  Workspaces were aged from a fixed `NOW` (2026-08-24), but `main()` sweeps with
  the real clock, so a "5-hour-old" workspace was 1,783 h old by November.
  `make_workspace()` takes a `now` argument; the `TestCli` tests use the real
  clock.
- **`test_cli_overrides_the_config_file` passed for the wrong reason.**  For
  the same cause, the workspace was a candidate whether or not
  `--min-age-hours` overrode the config; with the override disabled the old
  test still passed.  It now fails in that case.
- **`test_exit_exactly_at_the_minimum_uptime_is_not_fast` (supervisor) failed
  intermittently.**  `(t + 60.0) - t` is not exactly 60.0 when `t + 60` crosses
  a power of two, which happens to a real monotonic clock within 60 s below
  2^k (46% of values there).  The test now uses an exact start time.
- **The race-control test in `test_atomic_writes.py` skips** instead of
  failing when a machine never shows the in-place-write race; not observing
  it means the atomic-write test is unproven there, not that anything broke.

#### document-monitor could embed half-written files from github-sync (S-7)

**Problem:** github-sync wrote its normalised documents with
`Path.write_text`, which truncates before writing.  document-monitor reads the
same directories, so a run that coincided with a sync could hash and embed an
empty or partial file; the next run, up to 10 minutes later, corrected it.
The window widened when S-5 stopped the supervisor from waiting for scheduled
runs: before, the blocking dispatch happened to run github-sync and
document-monitor one after the other.  A real-process test confirms the race:
in-place writes of a 4 MB file produce partial reads.

**Fix:** all six github-sync write sites (three normalised documents, two raw
copies, the sync state file) use `common/fs.py`.  document-monitor skips
dot-files (`list_watched_files()`), so github-sync's temporary files — and any
left by a sync killed mid-write — are never embedded.  Only the file's own
name is checked: documents under `.github/`, which the `*.md` patterns already
sync, are indexed as before.

#### Supervisor: Ctrl-C produced spurious "killed by SIGTERM" warnings; children could outlive the supervisor (S-8, finding 7)

**Problem:** children shared the supervisor's process group.  Ctrl-C delivered
SIGINT to all of them at once; each child shut down by itself, and the
supervisor's SIGTERM then landed during the child's interpreter shutdown,
after Python had restored the default handler, so a cleanly stopped child was
reported as `killed by SIGTERM` (seen on aipanda033, 2026-11-06).  A
supervisor killed with SIGKILL also left its children running.

**Fix:** children start in their own session (`start_new_session=True`), so
terminal signals reach only the supervisor, which stops the children in order.
SIGHUP (terminal or tmux pane closed) is handled like SIGTERM — necessary now,
or the supervisor would die of the hang-up and leave children it no longer
shares a process group with.  On Linux each child sets
`prctl(PR_SET_PDEATHSIG, SIGTERM)`, re-checking `getppid()` to close the fork
race, so it is terminated when the supervisor dies for any reason.

#### `bamboo-cric` and `bamboo-ingestion` locked every other process out of their databases (S-1, S-2)

**Problem:** on aipanda033, with the cric daemon running under the supervisor,
`duckdb.connect('/data/bamboo/db/cric.db', read_only=True)` from another
process failed with `Could not set lock on file … Conflicting lock is held`.
Both agents opened their database in `_start_impl` and held the read-write
connection until `_stop_impl`.  DuckDB allows one read-write process *or* many
read-only ones, never both, so Bamboo MCP could not read `cric.db` or
`jobs.duckdb` while either agent ran.  The data also sat in the `.wal` file —
`cric.db` kept its Oct 9 timestamp — because DuckDB only checkpoints at about
16 MB of WAL or when the connection closes.

**Fix:** a file-backed agent holds no connection between writes.
`CricQueuedataFetcher` opens the file only for the SQL of a load (after the
CVMFS read and row building); `BigPandaJobsFetcher` opens it only for each
queue's write transaction (after the HTTP download, not across the
inter-queue sleep).  Both go through the new `short_lived_connection()`,
which retries briefly on a lock conflict, runs `CHECKPOINT` and always closes.
The explicit `CHECKPOINT` is needed: closing a connection does not checkpoint
while another connection in the same process shares the database.  A CRIC
load that still finds the file locked is retried at the next tick rather than
after the 10-minute refresh interval.  Both agents open and close the file once
at startup so a bad path or a held lock fails immediately.  `":memory:"` keeps
a single connection, as an in-memory database cannot outlive it.

#### First CRIC load skipped for up to 10 minutes after a host reboot

`CricQueuedataFetcher` used `_last_attempt = 0.0` to mean "never attempted"
and compared it with `time.monotonic()`, which counts from boot.  Within
`refresh_interval_s` of a reboot the first load looked recent and was skipped.
Found because the test container had been up for 201 s.  The sentinel is now
`None`.  (`GitHubDocSyncer` has the same pattern with a 1-hour interval and is
not changed here.)

#### Supervisor: a daemon that failed to launch was never retried (finding 1)

`_poll_daemons` iterated only over processes that had started, so a command
not on `PATH` produced one ERROR line and then nothing for the supervisor's
lifetime.  Restarts are now driven by daemon state: a launch failure counts as
a fast failure and is retried with back-off.

#### Supervisor: back-off was inert at 30 s polling and wedged at short polling (finding 3)

Back-off fired after more than three exits inside 60 s.  Exits observed 30 s
apart never reached that, so a crash-looping daemon restarted every 30 s
forever.  At short poll intervals the dead process handle was kept, so every
tick during back-off recorded the *same* exit again and re-armed the back-off
at 300 s — the daemon was never restarted (sandbox: 4 starts, 24 exit reports).
Each exit is now recorded exactly once, and back-off counts consecutive runs
shorter than 60 s: the first restart is immediate, then 5 s doubling to 300 s.

#### Supervisor: scheduled runs blocked the whole loop (finding 2)

A scheduled one-shot was waited for inside the tick, for up to its timeout
(2 h for github-sync).  Meanwhile no daemon was polled or restarted.  Scheduled
runs are now dispatched and reaped on later ticks; completions and timeouts are
noticed up to one poll interval late.

#### Supervisor: `--once` killed daemons before they started (finding 8)

`--once` sent SIGTERM within milliseconds of launching each daemon, before it
had installed its handler or opened its log file (`exited (rc=-15)`, no log
file).  It now lets daemons run for `--once-settle-s` (default 15 s), checks
they are alive, runs every scheduled agent once and waits for it, and exits 1
if any daemon died or any run failed.

#### Supervisor: signal deaths reported as clean shutdowns (finding 9)

`exited (rc=-15)` was logged at INFO, followed by `Supervisor stopped cleanly`.
Exits are now described in words (`exited with code 0`, `killed by SIGTERM`),
and a child killed by SIGTERM at shutdown is a WARNING.

#### Supervisor: children still running at the stop deadline were left alive

The shutdown wait loop broke out at the deadline without sending SIGKILL to
the remaining children.  Each child still running at the deadline is now
killed.  In-flight scheduled runs are also signalled through their process
handle and waited for, rather than sent SIGTERM by PID and abandoned.

#### `bamboo-ingestion --max-queues` / `--inter-queue-delay` dropped other settings

The overrides rebuilt `BigPandaJobsConfig` field by field, so any field not
listed was reset to its default — which would have silently disabled
retention.  They now use `dataclasses.replace`.


#### `CollectionRouter` sidecar slot overwrite — multi-agent clobber bug

**Root cause:** `CollectionRouter._load()` populated `self._data` with the
*entire* on-disk sidecar rather than only the entry owned by this instance.
When a second agent committed its swap, `_save()` called
`merged.update(self._data)`, which overlaid stale entries for *all other*
collections on top of whatever was on disk — erasing any fresh values written
by agents that had already swapped earlier in the same cycle.

**Symptom:** after a run where `bamboo_docs` swapped `__b → __a` (log line
confirmed the swap and invariant check passed), the sidecar still contained
`"bamboo_docs": "bamboo_docs__b"`.  Readers were directed to the empty old slot.

**Fix — three changes in `storage.py`:**

1. `_load()` is now a documented no-op.  `self._data` starts empty and is
   populated lazily.
2. `live_name()` performs a targeted per-key disk lookup the first time a
   logical name is accessed.  Only the entry for *this* logical name is loaded
   into `self._data`; no foreign entries are ever stored.
3. `_save()` no longer reassigns `self._data = merged` after the write.
   Keeping `self._data` scoped to this instance's own entries is what makes
   the read-modify-write overlay safe — `merged.update(self._data)` can only
   overwrite entries this instance explicitly controls.

**Regression test:** `tests/test_atomic_updates.py` —
`TestCollectionRouterSidecarSlotOverwrite` — three new tests:
`test_second_swap_does_not_clobber_first_swap`,
`test_five_agents_swap_in_alternating_cycle`, and
`test_non_swapping_agents_do_not_alter_sidecar`.

### Added

#### PDF chunk quality logging

After a PDF is chunked, `agent._ingest_file()` emits an INFO log line with a
quality summary: chunk count, total / min / median / max character lengths, and
a 120-character preview of the first chunk.  Example:

```
INFO chunk quality [my_paper.pdf]: 12 chunk(s), 34210 chars total — min=1823 median=3001 max=3110 — first: "Abstract — We present a new approach…"
```

Operators can use this to verify that text extraction produced sensible content
without querying ChromaDB directly.  Only PDF files receive this summary (other
formats produce shorter, well-understood content).

**New function:** `utils.summarise_chunks(path, chunks, *, preview_chars=120)`
returns the summary string; returns `""` for empty chunk lists (no log noise).

#### Scanned-PDF detection logging

`utils._extract_pdf()` now emits a `DEBUG` log line when pdfminer returns an
empty string, naming the offending file and suggesting the `ocrmypdf` remedy.
Previously an empty-text PDF silently appeared as "no text extracted" with no
indication of whether the PDF was scanned vs. genuinely empty.

**Documentation:** `README-document_monitor_agent.md` — new
[Adding PDF documents](#adding-pdf-documents) section covering text-based vs.
scanned PDFs, the chunk quality log format and how to interpret it, manual
chunk inspection via ChromaDB, and `ocrmypdf` pre-processing instructions.



#### `--log-file` support — document-monitor-agent

New `--log-file PATH` flag for `bamboo-document-monitor`.  When set, log output
is appended to `PATH` **in addition to** stderr.  The file and any missing parent
directories are created automatically.  A `RotatingFileHandler` is used (10 MB
per file, 5 backups, UTF-8 encoding).  The file handler uses the same format
string and `_SuppressNameAtInfo` filter as the stream handler, so console and
file output are identical (INFO records omit the logger hierarchy; WARNING and
above include it for easier diagnostics).

Typical daemon invocation:

```bash
bamboo-document-monitor \
  --watch /data/bamboo/rag/panda_docs panda_docs \
  --chroma-dir /data/bamboo/.chromadb \
  --log-file /data/bamboo/logs/document-monitor.log
```

**Changes:**

- `cli.py` — `build_parser()`: new `--log-file PATH` argument (default `None`).
- `cli.py` — new `_configure_logging(log_file, suppress_filter)` helper; no-op
  when `log_file` is `None`; called from `main()` after `basicConfig`.
- `cli.py` — `from logging.handlers import RotatingFileHandler` import added.

**Documentation:**

- `README-document_monitor_agent.md` — `--log-file` row added to CLI reference
  table; daemon example updated to show `--log-file` in context.
- `README.md` — document-monitor-agent feature list updated with `--log-file`.

**Test changes** (`tests/agents/document_monitor_agent/test_document_monitor_agent_cli.py`,
new file — first dedicated CLI tests for `document_monitor_agent`):

- `TestBuildParser` (6 tests) — parser defaults including `--log-file`.
- `TestSuppressNameAtInfo` (4 tests) — INFO name suppression, WARNING preservation.
- `TestConfigureLogging` (9 tests) — no-op on `None`; handler attachment; file
  creation; parent directory auto-creation; format string; rotation config;
  filter attachment; INFO name suppressed in file; WARNING name preserved.
- `TestResolveWatches` (5 tests) — `--watch`, legacy `--dir`, no-watches exit.
- `TestCheckpointPath` (5 tests) — filename derivation and uniqueness.

### Fixed

#### `collection_routing.json` overwrite bug — document-monitor-agent

**Root cause:** Each `DocumentMonitorAgent` creates its own `CollectionRouter`
instance backed by the same sidecar path.  `CollectionRouter._save()` was a
blind overwrite — it serialised only `self._data` (one instance's in-memory
dict) to the file.  Because each instance tracks only its own logical name, the
last agent to call `commit_swap()` would write a single-entry file, clobbering
every entry produced by the agents that preceded it.  After a full five-collection
monitor run the sidecar contained only the last collection processed.

**Fix:** `_save()` is now a **read-modify-write** operation.  Immediately before
writing, the current on-disk sidecar is re-read and parsed into a `merged` dict.
`self._data` is then overlaid on top (so our freshly swapped entry always wins
for our own logical name), and the merged dict is written atomically via
`os.replace`.  The in-memory `self._data` is then updated to the merged state so
subsequent reads stay coherent.

The atomic `os.replace` rename was already correct and is preserved unchanged.

**Changes:**

- `storage.py` — `CollectionRouter._save()`: replaced blind overwrite with
  read-modify-write merge using a `merged` dict; `self._data` updated to merged
  state after write.  Doc-string expanded to explain the concurrent-instance
  contract.

**Test changes** (`tests/test_atomic_updates.py`):

- `TestCollectionRouter.test_concurrent_instances_preserve_all_entries` —
  five independent `CollectionRouter` instances sharing one sidecar; verifies
  all five entries survive after sequential swaps.
- `TestCollectionRouter.test_save_merges_without_clobbering_existing_entries` —
  two instances write independent entries; verifies neither is clobbered.

#### `load_config()` missing `collection` field — github-doc-sync-agent

**Root cause:** `load_config()` in `github_markdown_sync.py` and
`_load_repo_configs()` in `cli.py` are two independent code paths that both
construct `RepoConfig` from YAML.  `_load_repo_configs()` (used by the CLI
entry-point) correctly read and forwarded the `collection` field, but
`load_config()` (the lower-level library function) did not — silently dropping
`collection` for any caller that used it directly.  This is an instance of the
documented CLI dual-path gotcha.

**Changes:**

- `github_markdown_sync.py` — `load_config()`: added
  `collection=entry.get("collection")` to the `RepoConfig` constructor call.
  Both YAML parsing paths now produce identical `RepoConfig` values for all
  fields.

**Test changes** (`tests/agents/github_doc_sync_agent/test_github_doc_sync_agent.py`):

- New test class `TestLoadConfigCollectionParity` (5 tests):
  - `test_load_config_propagates_collection`
  - `test_load_config_collection_none_when_absent`
  - `test_load_config_multiple_collections`
  - `test_load_config_and_cli_load_repo_configs_agree` — cross-checks that
    `load_config()` and `_load_repo_configs()` produce identical `collection`
    values for the same YAML input.
  - `test_load_config_collection_mixed_present_and_absent`

#### Silent `DummyEmbedder` fallback — document-monitor-agent

**Root cause:** When the `all-MiniLM-L6-v2` sentence-transformers model is not
in the HuggingFace cache (e.g. on a machine with no outbound internet such as
`aipanda033`), `LangchainHuggingFaceAdapter` silently fell back to a
`DummyEmbedder` that returns zero-vectors.  The agent continued running,
writing zero-vector embeddings into every ChromaDB collection.  Vector
similarity search became completely non-functional with no error logged.

There was no way to supply an explicit local model path — the model name
`"all-MiniLM-L6-v2"` was hardcoded, relying entirely on the HF cache lookup.

**Changes:**

- `document_monitor_agent/cli.py` — `build_parser()`: new `--model-path PATH`
  argument.  Accepts the absolute path to a locally cached
  `sentence-transformers` model directory.

- `document_monitor_agent/cli.py` — `_build_embedder(model_path=None)`:
  - When `model_path` is provided the adapter is constructed with that path as
    `model_name`.
  - After construction, if the adapter's `_embedder` is a `DummyEmbedder`
    instance **and** `model_path` was given, a `RuntimeError` is raised
    immediately — the process exits rather than ingesting corrupt embeddings.
  - When `model_path=None` (default) the `DummyEmbedder` fallback is still
    silent for backward compatibility with dev and CI environments.

- `document_monitor_agent/cli.py` — `_build_agents()`: passes
  `args.model_path` through to `_build_embedder()`.

- `supervisor-agent.yaml` — `document-monitor` command: two lines added:
  ```yaml
  - --model-path
  - /data/models/sentence-transformers/all-MiniLM-L6-v2
  ```
  Update the path to the actual location of the cached model on the host.
  A wrong path now causes the agent to exit at startup with a clear error
  message rather than silently degrading.

**Test changes** (`tests/agents/document_monitor_agent/test_document_monitor_cli.py`):

- New test class `TestModelPathFlag` (9 tests):
  - `test_model_path_default_is_none`
  - `test_model_path_is_accepted`
  - `test_build_embedder_no_path_uses_default_name`
  - `test_build_embedder_with_path_forwards_path`
  - `test_build_embedder_raises_when_path_given_and_dummy_loaded`
  - `test_build_embedder_does_not_raise_when_no_path_and_dummy`
  - `test_build_embedder_does_not_raise_when_real_embedder_loaded`
  - `test_build_agents_passes_model_path_to_embedder`
  - `test_main_exits_when_model_path_invalid`

**Operator note:** On `aipanda033`, copy or symlink the cached model to a
stable path (e.g. `/data/models/sentence-transformers/all-MiniLM-L6-v2`),
update `supervisor-agent.yaml` with that path, then **delete all ChromaDB
collections and re-run the document monitor** to replace the zero-vector
embeddings with real ones.  See README-document_monitor_agent.md for the
re-ingestion procedure.

#### `collection_routing.json` sidecar correctness — document monitor agent

**Root cause:** `CollectionRouter.live_name()` called `_save()` on first
access, writing `logical -> logical__a` to the sidecar before any ingestion
had occurred.  If the agent process crashed or was interrupted before the
first `commit_swap()` completed, the sidecar permanently pointed at an empty
`__a` slot while the ingested data lived in `__b`.  bamboo-mcp readers
following the sidecar saw zero documents and the LLM answered "not enough
information".  This is root-cause #3 identified in the 2026-06-16 handover.

**Changes:**

- `storage.py` — `CollectionRouter.live_name()`: removed the eager `_save()`
  call.  The in-memory default (`__a`) is still used for slot arithmetic, but
  the sidecar is **not** written until `commit_swap()` succeeds.  The sidecar
  now only ever reflects slots that contain committed, populated data.

- `storage.py` — `CollectionRouter.commit_swap()`: added a post-swap
  invariant check via the new `ChromaWrapper.collection_count()` helper.
  After the atomic sidecar write, the new live collection's document count is
  verified to be > 0.  If it is 0, a `RuntimeError` is raised so the cycle
  fails loudly instead of silently serving an empty corpus.  (The sidecar is
  not rolled back — the slot is live and will be repopulated on the next
  cycle.)

- `storage.py` — `CollectionRouter.verify_routing_invariant(chroma)`: new
  public method that snapshots all collection counts and checks every sidecar
  entry.  Returns a list of `"[OK]/[BROKEN] logical -> physical (N docs)"`
  lines; raises `RuntimeError` listing all broken entries.  Called by
  `_tick_impl` after every successful swap and available standalone via
  `scripts/verify_routing.py`.

- `storage.py` — `ChromaWrapper.collection_count(name)`: new helper that
  returns the document count for a single named collection (0 if absent).

- `storage.py` — `ChromaWrapper.all_collection_counts()`: new helper that
  returns `{name: count}` for all collections in one pass; used by
  `verify_routing_invariant`.

- `agent.py` — `DocumentMonitorAgent._tick_impl()`: after `commit_swap()`
  succeeds, calls `router.verify_routing_invariant(self.chroma)`.  Any
  broken entries are logged at ERROR and stored in `_last_error` without
  aborting the cycle (the newly ingested collection is live and valid; stale
  entries from previous partial runs are flagged for operator attention).

- `scripts/verify_routing.py`: new standalone operator script.  Reads
  `$BAMBOO_CHROMA_PATH/collection_routing.json`, compares every entry
  against live ChromaDB counts, and exits 0 (all OK) or 1 (broken entries
  found).  Run after a manual sidecar repair to confirm correctness.

**Test changes** (`tests/test_atomic_updates.py`):

- `test_first_access_writes_sidecar` → renamed to
  `test_first_access_does_not_write_sidecar` (inverted assertion — the
  sidecar must *not* exist after `live_name()` alone).
- `test_sidecar_write_is_atomic` — updated to trigger the sidecar write via
  `commit_swap()` rather than `live_name()`.
- All `test_commit_swap_*` tests updated to supply
  `mock_chroma.collection_count.return_value = 10`.
- New tests:
  - `test_commit_swap_raises_when_new_slot_is_empty`
  - `test_commit_swap_writes_sidecar_before_invariant_check`
  - `test_commit_swap_no_raise_when_count_positive`
  - `test_verify_routing_invariant_passes_all_ok`
  - `test_verify_routing_invariant_raises_on_empty_collection`
  - `test_verify_routing_invariant_raises_on_missing_collection`
  - `test_verify_routing_invariant_reports_all_broken_entries`
  - `test_verify_routing_invariant_mixed_ok_and_broken`
  - `test_verify_routing_invariant_empty_sidecar_passes`

**Operator note:** On `aipanda033` as of 2026-06-16 the sidecar was manually
corrected to point `atlas_docs` at `__b` (324 docs) and `bamboo_docs` at
`__b` (74 docs).  The next full ingestion cycle will overwrite the sidecar
via the fixed code path and the invariant will be verified automatically.

### Added

#### Multi-collection RAG ingestion — per-source ChromaDB collection routing

The document-monitor-agent and github-doc-sync-agent now support routing
documents from different source repositories into separate named ChromaDB
collections, eliminating cross-corpus contamination in RAG search results.

**Problem:** All repos previously shared a single `normalized_destination`
directory and a single ChromaDB collection (e.g. `atlas_docs`).  BM25 and
vector search over a mixed corpus caused Bamboo-internal documentation
(CHANGELOGs, tool docs) to dominate results for PanDA queries.

**Changes:**

- `RepoConfig` (`github_markdown_sync.py`) gains an optional `collection`
  field.  Each repo entry in `github-doc-sync-agent.yaml` can now declare
  which logical ChromaDB collection its normalised output belongs to.

- `github_doc_sync_agent/cli.py` — `_load_repo_configs()` reads and passes
  through the new `collection` field.

- `bamboo-document-monitor` CLI (`document_monitor_agent/cli.py`) replaces
  the single `--dir`/`--collection` pair with a repeatable
  `--watch DIR COLLECTION` argument.  Each pair runs one
  `DocumentMonitorAgent` instance (sequentially) and receives its own
  per-pair checkpoint file at
  `.document_monitor/checkpoints_<dir_name>_<collection>.json`.
  The legacy `--dir`/`--collection` flags are preserved as a deprecated
  backward-compatible alias.

- `github-doc-sync-agent.yaml` (bundled default and production config) is
  updated with explicit `collection:` fields and per-collection
  `normalized_destination` subdirectories:

  | Collection | Repos |
  |---|---|
  | `panda_docs` | `PanDAWMS/pilot3`, `PanDAWMS/pilot3.wiki`, `PanDAWMS/panda-docs` |
  | `atlas_docs` | `atlas/atlas-computing-docs` |
  | `bamboo_docs` | `PalNilsson/bamboo-mcp`, `PalNilsson/bamboo-mcp-services` |
  | `rucio_docs` | `rucio/documentation` |
  | `root_docs` | `root-project/root` |

- `supervisor-agent.yaml` updated: the `document-monitor` scheduled command
  now passes five `--watch` pairs (one per collection) instead of a single
  `--dir`.

- New test class `TestRepoConfigCollection` in
  `tests/agents/github_doc_sync_agent/test_github_doc_sync_agent.py`.

- New test file
  `tests/agents/document_monitor_agent/test_document_monitor_cli.py`
  covering parser, `_resolve_watches`, `_checkpoint_path`, `_build_agents`,
  and `main()` integration.

#### Atomic storage updates — zero-downtime reads during every write cycle

All three storage layers used by Bamboo MCP Services now guarantee that
concurrent readers (e.g. Bamboo MCP tools querying live data) **never observe
a gap, a partial write, or a torn state** while an agent is updating its data.

---

##### ChromaDB — blue/green slot rotation (`document-monitor-agent`)

The `document-monitor-agent` now maintains two physical ChromaDB collections
per logical collection name (the *blue* and *green* slots, named
`<collection>__a` and `<collection>__b`).  Readers always address the currently
live slot; each update cycle writes into the idle slot and then promotes it
atomically:

1. The idle slot is **deleted and recreated from scratch** before any vectors
   are written.  This clears any embedding dimension locked in by a previous
   cycle, so a changed embedder model can never cause a dimension-mismatch
   error.
2. All chunks are embedded and written into the idle slot (no impact on
   readers).
3. A routing sidecar file (`<chroma-dir>/collection_routing.json`) is updated
   via `os.replace` — a POSIX atomic operation — to point the logical name at
   the newly-built slot.
4. The old live slot is deleted.

Between steps 2 and 4 the old slot remains fully queryable.  There is no
window where the collection is empty or partially filled.

**New class `CollectionRouter`** in
`agents/document_monitor_agent/storage.py` manages the sidecar and slot
selection.  It is crash-safe: a stale sidecar from a previous crash is simply
reloaded on the next start; a corrupt or missing sidecar defaults to slot `__a`.

**`ChromaWrapper.create_collection`** now calls `client.create_collection`
rather than `client.get_or_create_collection`.  The distinction is critical:
`get_or_create` reattaches to an existing collection and inherits its locked
embedding dimension; `create_collection` always starts with no dimension
constraint.

The `_health_details` report now includes a `chroma_live_slot` field showing
which physical slot is currently live (e.g. `atlas_docs__a`).

---

##### DuckDB — shadow-table rename (`cric-agent`, `ingestion-agent`, `duckdb_store`)

A new free function **`atomic_swap_table(conn, staging_name, live_name)`** in
`common/storage/duckdb_store.py` atomically promotes a fully-populated staging
table to become the live table using `ALTER TABLE RENAME`, a metadata-only
operation in DuckDB.  The entire rename is wrapped in a single short
transaction (three DDL statements, no data movement) so readers either see the
complete old table or the complete new one.

The previous pattern — `BEGIN; DROP TABLE; CREATE TABLE; INSERT many rows;
COMMIT` — had the DROP inside the transaction, which still creates a visible
gap for readers that start a fresh snapshot after the DROP but before the
COMMIT.  The rename pattern eliminates that gap entirely.

**`cric_fetcher._load`**: replaced the DROP-inside-transaction block with a
shadow-swap sequence: build into `queuedata_staging` (outside any transaction),
then call `atomic_swap_table` to flip `queuedata_staging` → `queuedata`
atomically.  The heavy bulk-insert work now happens entirely outside the
transaction.

**`DuckDBStore.write_table(overwrite=True)`**: same pattern — rows are written
into `<table>_staging` first, then promoted via `atomic_swap_table`.

**`schema._migrate_composite_pk`**: the bare `DROP TABLE` in the one-time
migration is now wrapped in `BEGIN/COMMIT/ROLLBACK`.

`atomic_swap_table` also cleans up any stale `<live>_retiring` table left over
from a previous crash, so the function is safe to call repeatedly without
manual cleanup.

---

**New test file `tests/test_atomic_updates.py`** — 26 tests covering:

- `atomic_swap_table`: first-run (no live table), normal swap, stale-retiring
  recovery, rollback-on-error preserves live, repeated swaps.
- `DuckDBStore.write_table(overwrite=True)`: content correctness, concurrent
  reader continuity (file-backed DB, dedicated read connection).
- `CricQueuedataFetcher._load`: first load, reload replaces content, concurrent
  reader never sees zero rows, no staging table left behind, empty-data guard.
- `CollectionRouter`: slot defaults, sidecar persistence across instances,
  swap alternation, crash recovery, multi-collection independence, atomic
  `.tmp` handling.
- `ChromaWrapper.create_collection`: verifies the client method called,
  confirms `_ingest_file` issues delete-before-create on the idle slot.

**Changed files:**

- `src/bamboo_mcp_services/common/storage/duckdb_store.py` — new
  `atomic_swap_table` function; `write_table(overwrite=True)` rewritten to use
  shadow-swap.
- `src/bamboo_mcp_services/agents/cric_agent/cric_fetcher.py` — `_load`
  rewritten; `_create_table` renamed to `_create_staging_table`; `_insert_rows`
  gains a `table` parameter.
- `src/bamboo_mcp_services/common/storage/schema.py` — `_migrate_composite_pk`
  DROP wrapped in transaction.
- `src/bamboo_mcp_services/agents/document_monitor_agent/storage.py` — new
  `CollectionRouter` class; `ChromaWrapper.create_collection` fixed to call
  `client.create_collection`.
- `src/bamboo_mcp_services/agents/document_monitor_agent/agent.py` —
  `__init__` wires up `CollectionRouter`; `_ingest_file` rewritten with
  blue/green swap; `_health_details` adds `chroma_live_slot`.
- `tests/test_atomic_updates.py` — new, 26 tests.
- `README-document_monitor_agent.md` — updated design guarantees, re-ingestion,
  and operational guidance for the new storage layout.
- `README.md` — updated `document-monitor-agent` description and common
  pitfalls.

---

### Added (prior unreleased)

A new `dashboard-agent` serves a dark-themed, single-page web UI for monitoring
the Bamboo MCP Services system in real time.  It starts a
[FastAPI](https://fastapi.tiangolo.com/) / [uvicorn](https://www.uvicorn.org/)
HTTP server in a background daemon thread and exposes REST endpoints that the
dashboard polls on a configurable auto-refresh interval.

```bash
# Serve the dashboard (reads jobs.duckdb and cric.duckdb by default):
bamboo-dashboard

# Custom paths and port:
bamboo-dashboard --jobs-db /data/jobs.duckdb --cric-db /data/cric.duckdb --port 9090

# Start, verify the server is up, print the URL, then exit:
bamboo-dashboard --once
```

**Dashboard panels:**

| Panel | Data source |
|---|---|
| Database status bar (header) | `/api/status` — liveness indicator for both DuckDB files |
| Job summary (doughnut chart + badges) | `/api/jobs/summary` — total count and breakdown by status |
| Jobs by queue (bar chart) | `/api/jobs/by_queue` — top 20 queues by job count |
| Queue status (doughnut chart) | `/api/queues` — CRIC queue count by status |
| Cloud distribution (bar chart) | `/api/queues` — top 15 clouds by queue count |
| Error summary (table) | `/api/errors` — top 25 error codes from `errors_by_count` |

**Design highlights:**

- **Read-only DuckDB** — every endpoint opens a `read_only=True` connection per
  request and closes it immediately.  Safe to run alongside the writing agents;
  DuckDB's MVCC guarantees a consistent committed snapshot.
- **Background daemon thread** — uvicorn runs in a `threading.Thread(daemon=True)`.
  `_tick_impl` verifies the thread is still alive; a dead thread causes
  `RuntimeError` so the supervisor can restart the process.
- **No build step** — the dashboard UI is a self-contained `static/index.html`
  that imports Tailwind CSS and Chart.js from CDNs.
- **`__REFRESH_INTERVAL__` substitution** — the HTML template placeholder is
  replaced at serve time with the configured `--refresh` value.
- **Graceful shutdown** — `_stop_impl` sets `uvicorn.Server.should_exit = True`
  and joins the thread with a 5-second timeout.

**New files:**

- `src/bamboo_mcp_services/agents/dashboard_agent/__init__.py`
- `src/bamboo_mcp_services/agents/dashboard_agent/agent.py` — `DashboardConfig`,
  `DashboardAgent`, and `build_app()` with five route groups.
- `src/bamboo_mcp_services/agents/dashboard_agent/cli.py` — `bamboo-dashboard`
  entry point.
- `src/bamboo_mcp_services/agents/dashboard_agent/static/index.html` — the
  single-page monitoring dashboard.
- `tests/agents/dashboard_agent/__init__.py`
- `tests/agents/dashboard_agent/test_dashboard_agent.py` — 25 tests covering
  config defaults, agent lifecycle state transitions, thread-liveness checks,
  `__REFRESH_INTERVAL__` injection, all REST endpoints (success and DB-error
  paths), and health detail formatting.
- `README-dashboard_agent.md` — full operator guide.

**`pyproject.toml`** — added `bamboo-dashboard` entry point.

**`README.md`** — updated status table (`dashboard-agent` now ✅ Ready), added
"Run the dashboard agent" section to Getting started, added agent description
with key features, updated repository layout.

**`CLAUDE.md`** — added `dashboard-agent` to the agent table, run-instructions
block, repository layout, tests tree, and a new `dashboard_agent — key design
decisions` section.  Agent-creation checklist updated to cite `dashboard_agent`
as the template for HTTP-server agents.

---

### Added (prior unreleased)

#### `supervisor-agent` — single entry point for the full system

A new `supervisor-agent` manages all other Bamboo MCP Services agents as child
subprocesses.  Operators no longer need to start, monitor, or restart individual
agents manually.

```bash
bamboo-supervisor --config supervisor-agent.yaml
```

**Two operating modes, configurable per agent:**

* **`daemon`** — the agent process runs indefinitely.  The supervisor polls it
  every `health_poll_interval_s` seconds and restarts it if it exits.
  Rapid-restart loops trigger exponential back-off (5 s → 10 s → 20 s … capped
  at 300 s) to prevent hammering a failing dependency.

* **`scheduled`** — a short-lived `--once` process is launched on a fixed
  `interval_s` cadence.  The supervisor waits for it to complete, records the
  exit code, then schedules the next run.  Runs that exceed `run_timeout_s` are
  killed and an error is logged.

**Default configuration** (in `supervisor-agent.yaml`) starts:

| Agent | Mode | Cadence |
|---|---|---|
| `cric` | daemon | continuous |
| `ingestion` | daemon | continuous (waits for `cric.duckdb`) |
| `github-sync` | scheduled | every hour |
| `document-monitor` | scheduled | every 10 minutes |

**Dependency ordering** — the `depends_on_file` / `depends_timeout_s` config
keys allow an agent to wait for a file written by another agent before starting.
Used to ensure `cric.duckdb` is populated before the ingestion agent reads it.

**Operational features:**

* `bamboo-supervisor --status` prints a JSON config summary and exits — no
  processes are started.  Useful for verifying configuration on a new machine.
* `bamboo-supervisor --once` starts all agents, runs one health-poll tick
  (dispatching due scheduled jobs), logs the health report as JSON, then stops
  cleanly.
* Rotating log file (`supervisor-agent.log`, 10 MB × 5 backups); each managed
  agent continues writing to its own separate log.
* Clean SIGTERM / SIGINT propagation: the supervisor forwards SIGTERM to all
  children and waits `stop_timeout_s` before escalating to SIGKILL.

**Future extension point** — a lightweight HTTP health endpoint
(`GET /health → JSON`) is planned for remote deployments.  The data structure
is already fully defined in `SupervisorAgent.health()`; the HTTP layer will be
a thin wrapper added in a future release.  See `TODO: HTTP health endpoint`
comments in `agent.py`.

**New files:**

* `src/bamboo_mcp_services/agents/supervisor_agent/__init__.py`
* `src/bamboo_mcp_services/agents/supervisor_agent/scheduler.py` — per-agent
  scheduling state (`DaemonState`, `ScheduledState`, `AgentConfig`).  Pure
  Python with no subprocess calls, making it fully unit-testable in isolation.
* `src/bamboo_mcp_services/agents/supervisor_agent/agent.py` — `SupervisorAgent`
  implementation.
* `src/bamboo_mcp_services/agents/supervisor_agent/cli.py` — `bamboo-supervisor`
  entry point.
* `src/bamboo_mcp_services/resources/config/supervisor-agent.yaml` — default
  config covering all four production agents.
* `tests/agents/supervisor_agent/test_supervisor_agent.py` — 22 tests covering
  daemon start/restart/back-off/stop, scheduled dispatch/skip/timeout/advance,
  dependency waiting, config loading, and the `--status` / `--once` CLI flags.
  All subprocess interaction is mocked.
* `README-supervisor-agent.md` — full operator guide.

**`pyproject.toml`** — added `bamboo-supervisor` entry point.

**`README.md`** — updated status table (supervisor-agent now ✅ Ready), added
"Run the supervisor" section to Getting started, updated repository layout,
added link to `README-supervisor-agent.md`.

### Added

#### Configurable ChromaDB collection name in `document-monitor-agent`

The `bamboo-document-monitor` CLI now accepts a `--collection` flag that sets
the ChromaDB collection name at runtime.  Previously the name was hardcoded as
`"atlas_docs"`, making it impossible to ingest separate document corpora into
distinct collections without modifying source code.

```bash
bamboo-document-monitor \
  --dir ../CGSim-RAG \
  --chroma-dir ../chromadb-cgsim \
  --collection cgsim_docs \
  --once
```

The default remains `"atlas_docs"` so existing invocations are unaffected.
When running multiple corpora, use a distinct `--collection` **and** a distinct
`--checkpoint-file` per invocation to keep file state fully isolated.

Implementation: `build_parser()` gains a `--collection` argument; `_build_agent()`
passes `args.collection` to `DocumentMonitorAgent(name=...)`.

#### Generic git repository support in `github-doc-sync-agent`

The `github-doc-sync-agent` can now sync documentation from **any publicly-accessible
git repository**, not just GitHub or GitHub wikis.  This includes GitLab,
FramaGit, Bitbucket, Gitea, and any other host that exposes a public HTTPS clone URL.

To enable, set `git: true` and provide a `clone_url` in the repo entry:

```yaml
- name: simgrid/simgrid
  git: true
  clone_url: https://framagit.org/simgrid/simgrid.git
  branch: master
  destination: ./data/simgrid/raw
  normalized_destination: ./data/simgrid/normalized
  within_hours: 168
  include_patterns:
    - "docs/source/*.rst"
  normalize_for_rag: true
```

The `name` field is used for logging, directory naming, and RAG metadata only
— it does not need to match an actual GitHub owner/repo path.  The `branch`
field is respected and passed as `-b` to `git clone`.

Implementation details:

- New `git: bool = False` and `clone_url: Optional[str] = None` fields on `RepoConfig`.
- New `sync_git_repo()` function in `github_markdown_sync.py` that clones the
  repository via `clone_url`, reads the HEAD SHA and committer datetime, applies
  the same `within_hours` and SHA-unchanged skip logic as the other paths, and
  copies and normalises matching files identically to `sync_wiki_repo()`.
- `sync_repo()` dispatch order: `wiki=True` → `sync_wiki_repo()`, `git=True` →
  `sync_git_repo()`, otherwise → GitHub REST API path.
- `load_config()` and `_load_repo_configs()` (CLI) both read the new fields,
  defaulting to `False`/`None` when absent.
- Generic git clones do not count against the GitHub REST API rate limit.
- 9 new tests covering dispatch routing, missing `clone_url` validation, branch
  flag passing, file copy and normalisation, SHA-unchanged skip, and
  `load_config` YAML parsing.

#### GitHub wiki support in `github-doc-sync-agent`

The `github-doc-sync-agent` can now sync **GitHub wiki repositories** in
addition to regular repositories.  GitHub wikis are not accessible via the
REST API, so a `git clone --depth 1` path is used instead.

To enable, add `wiki: true` to any repo entry in the YAML config and use
`owner/repo.wiki` as the `name`:

```yaml
- name: PanDAWMS/pilot3.wiki
  wiki: true
  destination: ../raw
  normalized_destination: ../RAG
  within_hours: 10
  include_patterns:
    - "*.md"
  normalize_for_rag: true
```

Implementation details:

- New `wiki: bool = False` field on `RepoConfig`.
- New `sync_wiki_repo()` function in `github_markdown_sync.py` that clones the
  wiki via `https://github.com/{owner}/{repo}.wiki.git`, reads the HEAD SHA and
  committer datetime with `git rev-parse HEAD` / `git log -1 --format=%cI`,
  applies the same `within_hours` and SHA-unchanged skip logic as the REST
  path, copies matching files to `destination`, and optionally normalises them
  into `normalized_destination`.
- `sync_repo()` now dispatches to `sync_wiki_repo()` when `cfg.wiki` is
  `True`, leaving the existing REST API path completely unchanged.
- `load_config()` and `_load_repo_configs()` (CLI) both read the new `wiki`
  field, defaulting to `False` when absent.
- The `branch` config key is silently ignored for wiki repos — `git clone`
  always fetches the default branch.
- Wiki clones do not count against GitHub's REST API rate limit.
- 8 new tests covering dispatch, URL construction, file copy and
  normalisation, `within_hours` skip on second run, and `load_config` parsing.

---

## [1.0.0] — 2026-04-08

First stable release.  All four agents (`ingestion`, `cric`, `document-monitor`,
`github-doc-sync`) are production-ready.  This release focuses on correctness
under concurrent read/write access, operational observability, and release
tooling.

### Fixed

#### Concurrency — DuckDB torn-read protection

All database write operations that involve multiple SQL statements are now
wrapped in explicit `BEGIN` / `COMMIT` / `ROLLBACK` transactions.  Before this
fix, a query arriving from AskPanDA (via the Bamboo MCP tool) during a write
cycle could observe a missing table, an empty table, or a partially-inserted
result.

- **`cric_fetcher._load()`** — the full `DROP TABLE → CREATE TABLE → INSERT`
  sequence for `queuedata` is now a single atomic transaction.  Concurrent
  readers always see either the previous complete snapshot or the new one.
- **`DuckDBStore.write_table(overwrite=True)`** — same fix applied to the
  generic overwrite path used by the ingestion agent's source history tables.
- **`BigPandaJobsFetcher._fetch_and_persist()`** — the three-table write
  (`jobs` upsert + `selectionsummary` replace + `errors_by_count` replace) for
  each queue is now a single transaction.  A reader can never observe a state
  where some tables have been updated for a cycle and others have not.

#### Concurrency — ChromaDB staging swap

`DocumentMonitorAgent._ingest_file()` previously deleted old chunks from the
live ChromaDB collection and then inserted new ones, leaving a window where
the document was invisible to concurrent queries.  The update path now uses an
atomic staging swap:

1. Write all new chunks into a temporary `<name>__staging` collection.
2. Delete the old chunks from the live collection.
3. Insert from staging into the live collection.
4. Drop the staging collection (in a `finally` block).

If the staging write fails the live collection is never touched.  If the swap
step fails the old chunks remain visible.

### Added

#### `scripts/bump_version.py` — release versioning script

A new script for bumping the version string across all relevant files in one
command:

```bash
python scripts/bump_version.py 0.1.0 1.0.0
```

Validates both version strings against PEP 440, reports each file updated, and
exits non-zero on any failure — safe to run in CI.  After a successful bump the
script prints a reminder to reinstall the package so agents pick up the new
version at runtime:

```
IMPORTANT: reinstall the package so agents report the new version at runtime:
    pip install -e .
```

#### `common/cli.py` — shared startup banner

A new `log_startup_banner(logger, prog)` helper in
`bamboo_mcp_services.common.cli` emits a consistent startup line on every
agent launch:

```
bamboo-cric  version=1.0.0  python=3.12.3
```

The version is resolved at runtime from the installed package metadata
(`importlib.metadata`) so it always reflects the version in `pyproject.toml`
without requiring a hardcoded constant.

Previously three of the four CLIs each contained an inline 9-line copy of this
logic, and `bamboo-document-monitor` had no version logging at all.  The helper
replaces all four with a single call.

#### Per-queue progress logging in `BigPandaJobsFetcher`

The ingestion agent now logs a progress line before fetching each queue,
showing the current position in the cycle:

```
BigPandaJobsFetcher: processing queue 'BNL' (10/230)
```

This makes it straightforward to monitor long cycles (e.g. 230 queues × 60 s
inter-queue delay ≈ 4 hours) and to identify which queue a failure or slowdown
is associated with.

#### New test coverage — 16 tests across 3 files

| File | What is tested |
|---|---|
| `tests/agents/cric_agent/test_cric_agent.py` | Transaction safety: successful load gives complete table; failed load ROLLBACK preserves previous snapshot; table never absent after a write |
| `tests/agents/ingestion_agent/test_bigpanda_jobs_fetcher.py` | Transaction safety: all three tables updated atomically; failed mid-write ROLLBACK leaves baseline intact |
| `tests/test_duckdb_store.py` *(new)* | `write_table` append and overwrite modes; ROLLBACK on insert failure preserves previous data; table existence after a failed overwrite; `record_snapshot` round-trips |

### Changed

- `bamboo-document-monitor` CLI now uses `log_startup_banner` and therefore
  logs version and Python information on startup, matching the other three
  agents.
- `DuckDBStore.write_table(overwrite=False)` is unchanged — the append path
  involves no DROP and was already safe.

### Notes for operators

**AskPanDA / Bamboo MCP read connections** — the transaction fixes above protect
against torn reads caused by the write process, but for full safety the MCP
query tool should open DuckDB files with `read_only=True`:

```python
conn = duckdb.connect(database="cric.db", read_only=True)
conn = duckdb.connect(database="jobs.duckdb", read_only=True)
```

DuckDB enforces a single-writer policy at the file level.  A second connection
opened with `read_only=False` (the default) while the agent holds the write
connection will either block or raise `IOException: Database is already open`.
`read_only=True` connections are explicitly allowed to coexist with one writer.

---

## [0.1.0] — initial development release

All four agents (`ingestion`, `cric`, `document-monitor`, `github-doc-sync`)
implemented and passing the full test suite.  Not yet recommended for
production use.
