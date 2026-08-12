# distributed-cache

A consistent-hashing router in Python that shards keys across multiple Redis
nodes, with synchronous replication and read failover on top.



[![tests](https://github.com/YOUR_USERNAME/YOUR_REPO/actions/workflows/tests.yml/badge.svg)](https://github.com/YOUR_USERNAME/YOUR_REPO/actions/workflows/tests.yml)

## What this is (and isn't)

Redis is used only as dumb per-node storage — three independent containers
that don't know about each other. All the distribution logic (consistent
hashing, routing, replication, read failover) is hand-written in `src/`.
That's the actual project. It is **not** a from-scratch reimplementation of
Redis's storage engine, and the README won't pretend otherwise: no
consensus protocol, no WAL, no leader election. It's a sharding + basic
replication layer, built in phases, with each phase's limitations stated
explicitly rather than glossed over.

## Why this exists

Built to actually work through the tradeoffs that show up in every
distributed-storage system, in isolation, rather than reading about them:
why consistent hashing beats `hash(key) % N` when the cluster resizes, what
"synchronous replication" costs you in write latency and availability
versus quorum writes, and why failover-on-read is a different (and easier)
problem than failover-of-membership.

## Architecture

```
                    ┌─────────────────────┐
   client code ───▶ │   ClusterClient      │  (src/cluster.py)
                    │   - sync writes to N │
                    │   - reads w/ failover│
                    └──────────┬───────────┘
                               │ uses
                    ┌──────────▼───────────┐
                    │  ConsistentHashRing   │  (src/hashring.py)
                    │  - returns [primary,  │
                    │    replica, ...]      │
                    └──────────┬───────────┘
                               │
              ┌────────────────┼────────────────┐
              ▼                ▼                ▼
        NodeClient       NodeClient        NodeClient
        (node-1)         (node-2)          (node-3)
              │                │                │
              ▼                ▼                ▼
        Redis :6379      Redis :6380      Redis :6381
        (Docker)         (Docker)         (Docker)
```

## Key design decisions (and their tradeoffs)

This is the part worth reading if you're evaluating the code, not just
running it.

| Decision | What it buys | What it costs |
|---|---|---|
| Consistent hashing over `key % N` | Adding/removing a node remaps ~1/N of keys instead of ~(N-1)/N — no cache-stampede on resize | Slightly more bookkeeping (virtual node ring) than a modulo |
| Synchronous replication (write to all `REPLICA_COUNT` nodes, wait for every ack) | Every replica that's up has identical data right after a successful write | Write latency is bounded by the *slowest* replica; a write raises `ReplicationWriteError` if even one target is down — no quorum mode yet |
| Read failover (try primary, fall to next replica in ring order) | A single dead node no longer means a failed read for the keys it owned | Failover order isn't health-aware — a permanently dead primary is retried (and times out) on every read until someone updates the ring by hand |
| Partial-write reporting instead of rollback | `ReplicationWriteError` tells you exactly which nodes got the write and which didn't, instead of hiding the inconsistency | It doesn't fix the inconsistency — that needs 2PC or a reconciliation process, neither of which exists here |
| Health checks reorder reads, never mutate the ring | Reads skip a known-dead node's socket timeout without risking routing keys to nodes that never held the data | A permanently dead node is never actually removed from the topology — someone still has to edit `config.py` eventually |

## Quickstart

```bash
docker compose up -d
py -3.10 -m venv venv
venv\Scripts\activate   # Windows: venv\Scripts\activate
python --version #Checks the Python Version is selected as mentioned
pip install -r requirements.txt

python -m pytest -v     # 20 tests, no Docker needed for these
```

To see failover in action, either run `demo.py` twice with a `docker stop`
in between, or run the automated version:
```bash
cd scripts && python chaos_demo.py
```

Or drive it by hand via the CLI:
```bash
cd src
python cli.py set user:1 alice
python cli.py get user:1
python cli.py which-nodes user:1
python cli.py --health-checks repl
```

```bash
docker compose down        # stop
docker compose down -v     # stop + wipe data volumes
```

## Folder structure

```
distributed-cache/
├── .github/workflows/tests.yml  # CI: runs pytest on every push
├── docker-compose.yml           # 3 independent Redis containers, healthchecked
├── requirements.txt
├── src/
│   ├── config.py                 # node topology + REPLICA_COUNT — edit here to grow the cluster
│   ├── hashring.py               # consistent hashing ring
│   ├── node.py                   # wraps ONE Redis connection, converts redis-py errors
│   ├── health.py                 # background liveness tracking, no ring mutation
│   ├── cluster.py                # public API: replicated writes, health-aware failover reads
│   ├── cli.py                    # command-line interface (get/set/delete/status/repl)
│   └── exceptions.py             # NodeUnavailableError, ReplicationWriteError
├── tests/
│   ├── test_hashring.py             # hashing math: determinism, bounded remap, distinct replicas
│   ├── test_cluster_replication.py  # replication + failover + health-aware ordering (mocked nodes)
│   └── test_health.py               # liveness tracking, flap protection (mocked nodes)
└── scripts/
    ├── demo.py                   # interactive demo, shows failover
    └── chaos_demo.py              # automated: stops/starts a real container, needs Docker
```


- **Phase 2 — CLI** (`src/cli.py`): `get`/`set`/`delete`/`status`/`which-nodes`
  as one-shot commands, plus a `repl` interactive shell. `--health-checks`
  enables the Phase 4 background monitor.
- **Phase 3 — replication + read failover**: writes go synchronously to
  `REPLICA_COUNT` nodes (`config.py`, default 2). `set`/`delete` raise
  `ReplicationWriteError` listing which nodes did and didn't get the write
  (see `src/exceptions.py` for why this is "all-or-error", not atomic
  "all-or-nothing"). `get` fails over to the next replica if one is
  unreachable.
- **Phase 4 — health checks** (`src/health.py`): a background thread pings
  every node and tracks liveness with flap protection (needs
  `failure_threshold` consecutive failures to mark dead, `recovery_threshold`
  consecutive successes to mark alive again). **Deliberately does not
  remove dead nodes from the hash ring** — doing so would recompute
  key ownership for every key that node used to serve, routing them to
  physical nodes that never held a copy of the data (there's no
  rebalancing in this project, so a "removed" node's data doesn't move
  anywhere first). Instead, `ClusterClient` reorders the (still-correct,
  still-stable) replica list per read to try known-alive nodes first —
  same failover guarantee as Phase 3, but skips paying a socket timeout
  against a node that's known to be down.
- **Phase 5 — automated chaos demo** (`scripts/chaos_demo.py`): stops a
  live container mid-run, proves reads keep succeeding (first via Phase 3
  failover, then faster via Phase 4 health-aware skip), restarts the
  container, confirms recovery. Needs Docker running locally — not part
  of CI.

Try it:
```bash
docker compose up -d
cd scripts && python chaos_demo.py
```

## What's still NOT done (by design, not yet built)

- **No automatic ring rebalancing.** The ring's key→node mapping never
  changes on its own — see the Phase 4 note above for why that's
  deliberate given the lack of data migration.
- **No quorum writes.** A write needs ALL `REPLICA_COUNT` nodes to succeed;
  there's no "succeed if 1 of 2 replicas ack" mode.
- **Multi-node failure isn't handled.** If more than `REPLICA_COUNT - 1`
  nodes for a given key are down simultaneously, `get`/`set` will raise —
  `chaos_demo.py`'s docstring calls this out explicitly rather than
  hiding it.




## Testing

```bash
cd tests && python -m pytest -v
```
