# Runbook: the services container on aipanda033

How to run, update and check the Bamboo MCP Services image on aipanda033
(Stage A). What the image contains and why is in
[README-container.md](./README-container.md).

---

## Conventions

| | |
|---|---|
| Container | `bamboo-services` |
| Image | `registry.cern.ch/askpanda/bamboo-mcp-services:<version>-<12-char commit>` |
| Checkout | `/data/bamboo/bamboo-mcp-services` (owned by atlpan) |
| Supervisor config | `/data/bamboo/supervisor/supervisor-agent.yaml` |
| Script configs | `/data/bamboo/config/*.yaml` |
| Logs | `/data/bamboo/supervisor/logs/` |
| Data | `/data/bamboo/db/` (DuckDB, ChromaDB), `/data/bamboo/rag/` (documents) |

- **Docker commands run as root.** atlpan is not in the `docker` group.
  - In an ordinary user's shell, `docker` may be Podman's emulation, rootless,
    with storage on AFS. Never build or run there.
  - The container's processes still run as atlpan (`--user 29817:1307`).
- **git and file edits run as atlpan,** so the checkout and configs stay owned
  by atlpan.
- **Never run two supervisors at once.** Two cric or two ingestion writers
  would write to the same DuckDB files. Stop the container before any
  `--once` run, and before starting the conda-based supervisor.
- The container's clock is UTC, so its log times are one hour behind Geneva
  (two in summer).

In every new root shell, paste this first:

```bash
IMAGE=registry.cern.ch/askpanda/bamboo-mcp-services
COMMON=(
  --network host                        # the host firewall blocks Docker's bridge network, DNS included
  --user 29817:1307 --group-add 0       # atlpan; group 0 gives access to $HOME in the image
  --pid=host                            # core-reaper must see Bamboo MCP's process IDs
  -v /data/bamboo:/data/bamboo
  -v /tmp/bamboo:/tmp/bamboo
  --mount type=bind,source=/cvmfs,target=/cvmfs,readonly,bind-propagation=rslave
  --mount type=bind,source=/etc/bamboo/secrets,target=/run/secrets/bamboo,readonly   # the BigPanDA token
)
LONG_RUNNING=(--restart unless-stopped --stop-timeout 45 --log-opt max-size=50m --log-opt max-file=3)
RUNNING_TAG=$(docker inspect -f '{{.Config.Image}}' bamboo-services 2>/dev/null); echo "running: ${RUNNING_TAG:-none}"
```

- `--stop-timeout 45` gives the supervisor its 30 s child timeout plus a
  margin.
- `--log-opt` caps Docker's own copy of the console output.

---

## Is it running and healthy?

```bash
docker ps --filter name=bamboo-services                  # STATUS ends in (healthy)
docker exec bamboo-services bamboo-supervisor --status --heartbeat-file /data/bamboo/supervisor/heartbeat.json
docker exec bamboo-services cat /opt/bamboo/build-info.json   # version, commit, lock and model hashes
```

- **`(healthy)`** comes from the image's `HEALTHCHECK`. It runs `--status`
  every 60 s and fails when the heartbeat is older than 120 s.
- **`--status`** exits 0 when the supervisor is running, and prints each
  script's state, last exit code and next run.

## Logs

```bash
docker logs --since 1h bamboo-services          # supervisor timeline plus every script's warnings and errors
docker logs -f bamboo-services                  # follow; Ctrl-C stops following, not the container
ls -lt /data/bamboo/supervisor/logs/            # each script's own rotating file, 10 MB x 5
grep -hE 'Traceback| ERROR ' /data/bamboo/supervisor/logs/*.log | tail -20
```

- **The console (`docker logs`)** shows the supervisor at INFO and every
  script at WARNING and above (S-33).
- **The full INFO detail** is in each script's file:
  - `supervisor-agent.log`
  - `cric-agent.log`
  - `ingestion-agent.log`
  - `github-doc-sync-agent.log`
  - `document-monitor-agent.log`
  - `core-reaper-agent.log`
- **For more detail from one script,** add `--log-level DEBUG` to its
  `command` in `supervisor-agent.yaml` and restart the container.
- **To see a script's INFO lines in `docker logs` too,** add
  `--console-level INFO` the same way.

---

## Start, stop, restart

```bash
docker stop bamboo-services       # SIGTERM to the supervisor; it stops every script cleanly
docker start bamboo-services      # same container, same image, same configuration
docker restart bamboo-services    # stop then start
```

- **A restart is needed after editing any YAML config.** The supervisor
  reads it once, at startup.
- **After a reboot** the container comes back by itself, because of
  `--restart unless-stopped` and Docker being enabled at boot.
  - A container you stopped by hand stays stopped after a reboot.
  - After any reboot, check with the commands under "Is it running and
    healthy?".

### Start from scratch, with a given image

Use this when the container does not exist yet, or after `docker rm`:

```bash
TAG=$IMAGE:<version>-<commit>                     # e.g. the tag from "Update after a code change"
pgrep -af 'bamboo-(supervisor|cric|ingestion|github-sync|document-monitor|core-reaper)'   # must print nothing
docker run -d --name bamboo-services "${COMMON[@]}" "${LONG_RUNNING[@]}" "$TAG"
```

### Back to the conda-based supervisor

```bash
docker stop bamboo-services
```

Then, as atlpan, start the conda supervisor in `screen` as before. Data on
`/data/bamboo` is in the same format either way: duckdb and chromadb are the
same versions inside and outside the image.

---

## Change the configuration (no rebuild)

Edit as atlpan, then restart as root:

```bash
vi /data/bamboo/supervisor/supervisor-agent.yaml   # or /data/bamboo/config/<script>.yaml
docker restart bamboo-services
docker logs --since 5m bamboo-services             # the supervisor lists every script, enabled or disabled
```

- **To turn a script off or on,** set `enabled: false` or `enabled: true` in
  its block in `supervisor-agent.yaml`.
- **Ingestion is off** until S-34 (the BigPanDA token) is in the image.

---

## Update after a code change

This rebuilds the image from the latest commit, runs a smoke test, and
switches the container to the new image. The services are down for about
5 minutes, mostly the smoke test.

**1. Pull, as atlpan:**

```bash
cd /data/bamboo/bamboo-mcp-services && git pull && git status --short   # must print nothing
```

`build.sh` refuses to build when tracked files have uncommitted changes.
Untracked files don't matter.

**2. Build, as root:**

```bash
git config --global --add safe.directory /data/bamboo/bamboo-mcp-services   # once per host
cd /data/bamboo/bamboo-mcp-services
df -h /                                                                      # the build needs a few GB free
IMAGE=$IMAGE docker/build.sh --network host                                  # about 4 minutes
NEW_TAG=$IMAGE:$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml | head -1)-$(git rev-parse --short=12 HEAD)
docker image ls "$IMAGE"                                                     # $NEW_TAG must be listed
```

**3. Check the image holds no configuration secrets:**

```bash
docker run --rm --network host --entrypoint sh "$NEW_TAG" -c '
  grep -rniE "token|secret|passw|api[_-]?key|bearer" \
      /opt/venv/lib/python3.12/site-packages/bamboo_mcp_services/resources/config/ || echo "no matches"'
```

Expect only the comment lines about `GITHUB_TOKEN`.

**4. Stop the running container, keeping it for a rollback:**

```bash
OLD_TAG=$(docker inspect -f '{{.Config.Image}}' bamboo-services); echo "$OLD_TAG"
docker stop bamboo-services && docker rename bamboo-services bamboo-services-old
pgrep -af 'bamboo-(supervisor|cric|ingestion|github-sync|document-monitor|core-reaper)'   # must print nothing
```

**5. Smoke test the new image, and let it finish.** It ends with `exit: 0`.
github-sync can take a few minutes.

```bash
docker run --rm "${COMMON[@]}" "$NEW_TAG" \
    --config /data/bamboo/supervisor/supervisor-agent.yaml \
    --log-file /data/bamboo/supervisor/logs/supervisor-once.log --once
echo "exit: $?"
```

- `exit: 1` means a script failed. Its own log under
  `/data/bamboo/supervisor/logs/` says why.
- To go back, skip step 6 and follow "Roll back" with the old container.

**6. Start the new container and check it:**

```bash
docker run -d --name bamboo-services "${COMMON[@]}" "${LONG_RUNNING[@]}" "$NEW_TAG"
docker ps --filter name=bamboo-services                    # (healthy) after about a minute
docker exec bamboo-services cat /opt/bamboo/build-info.json   # commit = the one you pulled
docker rm bamboo-services-old
```

**7. Push, then log out of the registry:**

```bash
docker login registry.cern.ch          # username and CLI secret from your registry.cern.ch profile
docker push "$NEW_TAG"
docker logout registry.cern.ch         # login stores the secret unencrypted in /root/.docker/config.json
```

**8. Free disk space.** Keep the new image and the one before it:

```bash
docker builder prune -f
docker image ls "$IMAGE"
docker image rm <tag older than $OLD_TAG>       # one per old tag
df -h /
```

### Roll back

**If the old container still exists** (step 6 not finished):

```bash
docker rm -f bamboo-services 2>/dev/null
docker rename bamboo-services-old bamboo-services && docker start bamboo-services
```

**Otherwise,** start a fresh container from the previous image:

```bash
docker rm -f bamboo-services
docker run -d --name bamboo-services "${COMMON[@]}" "${LONG_RUNNING[@]}" "$OLD_TAG"
```

---

## Run one script by hand

While the container runs, only read-only tools are safe to run next to it:

```bash
docker exec bamboo-services bamboo-core-reaper --config /data/bamboo/config/core-reaper-agent.yaml --once --log-file ''
```

The other scripts write the same files as their scheduled copies, so stop the
container first and run them alone:

```bash
docker stop bamboo-services
docker run --rm "${COMMON[@]}" --entrypoint bamboo-github-sync "$RUNNING_TAG" \
    --config /data/bamboo/config/github-doc-sync-agent.yaml --once --log-file ''
docker start bamboo-services
```

- Without a log file, the console shows `--log-level` (INFO). Add
  `--log-level DEBUG` for more.
- **To force one repository to download again,** delete its state file
  before the run:
  `rm /data/bamboo/tmp/<owner>/<repo>/.sync_state.json`.

## Check the vector store

Read-only, so safe while the container runs:

```bash
docker exec bamboo-services python /data/bamboo/supervisor/check_chroma_store.py \
  --chroma-dir /data/bamboo/db/chromadb-v2 \
  --checkpoint-dir /data/bamboo/document_monitor-v2 \
  --model-path /opt/bamboo/models/sentence-transformers/all-MiniLM-L6-v2 \
  --watch /data/bamboo/rag/panda_docs panda_docs \
  --watch /data/bamboo/rag/atlas_docs atlas_docs \
  --watch /data/bamboo/rag/bamboo_docs bamboo_docs \
  --watch /data/bamboo/rag/rucio_docs rucio_docs \
  --watch /data/bamboo/rag/root_docs root_docs
echo "exit=$?"
```

- **The expected result** is `ALL HEALTHY` and `exit=0`:
  - each collection has the same `live`, `checkpoint` and `disk` counts;
  - the minimum cosine is 1.000000.
- **If a collection was added to or removed from document-monitor's
  `--watch` list,** change the `--watch` lines here to match.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `(unhealthy)` in `docker ps` | The supervisor stopped writing its heartbeat | `docker logs --since 15m bamboo-services`; then `docker restart bamboo-services` |
| DNS errors, "Connection refused" for 137.138.16.5 / .17.5 | Started without `--network host`; the firewall blocks the bridge network | Re-create the container with `"${COMMON[@]}"` |
| `Permission denied` on `/data/bamboo` with SELinux enforcing | Labels on the bind mounts | Add `--security-opt label=disable` to `COMMON` |
| `build.sh`: "Tracked files have uncommitted changes" | Local edits in the checkout | `git status`; commit, or `git restore` the files |
| `git pull` refuses, listing `*.pyc` files | Compiled files in an old checkout | `git restore -- $(git ls-files -m '*.pyc')`, then pull again |
| `unauthorized` on `docker push` | Not logged in, or the CLI secret expired | `docker login registry.cern.ch` with a new CLI secret |
| `No space left on device` during a build | Old images and build cache | Step 8 of "Update after a code change" |
| `locked by another process` in cric or ingestion logs | A second supervisor or a manual run is writing | `pgrep -af bamboo-`; stop the extra one |

Rebuilding the runtime lock, and regenerating the model manifest after the
model changes, are described in
[README-container.md](./README-container.md).
