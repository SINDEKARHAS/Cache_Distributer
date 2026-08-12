#  Distributed Cache

> **A hands-on distributed systems project built with Python, Redis & Docker — focused on what happens when your cache grows and a Redis node goes down.**

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python)](https://www.python.org/)
[![Redis](https://img.shields.io/badge/Redis-7-red?logo=redis)](https://redis.io/)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker)](https://www.docker.com/)
[![Tests](https://img.shields.io/badge/Tests-20%20passing-success)](#-testing)
[![CI](https://img.shields.io/badge/CI-GitHub%20Actions-2088FF?logo=githubactions)](#-continuous-integration)

---

##  What is this project?

Imagine an application suddenly getting **millions of requests**.

A single Redis instance may become a bottleneck — and worse, if that Redis node goes down, your application can lose access to cached data.

So I built a small distributed cache to explore a simple question:

> **"Can we spread cache data across multiple Redis nodes and still serve reads when one node fails?"**

The answer in this project is:

```text
             ┌──────────────────────┐
             │       CLIENT         │
             └──────────┬───────────┘
                        │
                        ▼
             ┌──────────────────────┐
             │  CONSISTENT HASHING  │
             │   Where is my key?   │
             └──────────┬───────────┘
                        │
                 ┌──────┴──────┐
                 ▼             ▼
              PRIMARY       REPLICA
                 │             │
                 └──────┬──────┘
                        ▼
               ┌────────────────┐
               │ Redis Cluster  │
               │  3 independent │
               │     nodes      │
               └────────────────┘
                        │
                        ▼
                 Health Monitor
                        │
                 Node goes DOWN?
                        │
                        ▼
                 🔄 Read Failover
```

**No Redis Cluster is used here.**

The interesting part is that the **distribution, replication, health monitoring and failover logic are implemented in Python**.

---

#  The Problem I Wanted to Solve

A basic cache looks like this:

```text
Application ─────── Redis
```

Simple. But now imagine Redis goes down:

```text
Application ─────── ❌ Redis
                       DOWN
```

What if we have multiple Redis nodes?

```text
                    ┌── Redis #1
Application ────────┼── Redis #2
                    └── Redis #3
```

Now we have a new problem:

> **Which node should store a particular key?**

And another:

> **What happens when that node suddenly disappears?**

This project addresses both.

---

#  Architecture

```text
                         ┌──────────────┐
                         │    Client    │
                         └──────┬───────┘
                                │
                                ▼
                    ┌─────────────────────┐
                    │    ClusterClient    │
                    │                     │
                    │  GET / SET / DELETE │
                    └──────────┬──────────┘
                               │
                               ▼
                    ┌─────────────────────┐
                    │  Consistent Hash    │
                    │       Ring          │
                    │                     │
                    │  Key  Primary      │
                    │        Replicas     │
                    └──────────┬──────────┘
                               │
              ┌────────────────┼────────────────┐
              │                │                │
              ▼                ▼                ▼
        ┌───────────┐    ┌───────────┐    ┌───────────┐
        │  Redis 1  │    │  Redis 2  │    │  Redis 3  │
        │   :6379   │    │   :6380   │    │   :6381   │
        └───────────┘    └───────────┘    └───────────┘
              ▲                ▲                ▲
              └────────────────┼────────────────┘
                               │
                       ┌───────▼────────┐
                       │ Health Monitor │
                       │  PING / FAIL   │
                       │  RECOVERY      │
                       └────────────────┘
```

Each Redis instance is **independent**.

Python acts as the layer that understands:

- where a key belongs
- which replicas should receive it
- whether a node is healthy
- where to read when the primary fails

---

#  1. Consistent Hashing

The first problem is **key distribution**.

A simple approach would be:

```python
hash(key) % number_of_nodes
```

It works — until the cluster changes.

Suppose we have:

```text
3 nodes  4 nodes
```

With modulo hashing, a large number of keys can suddenly map to different nodes.

That means:

```text
❌ More cache misses
❌ More data movement
❌ More load on the application
```

### So I used Consistent Hashing.

Think of it as a circular map:

```text
                         Node 1

                    ─────────────
                   │             │  
              Node 3│           │Node 2
                    │             │
                    ─────────────
```

A key is hashed onto the ring and assigned to the next node clockwise.

### Why virtual nodes?

Each physical Redis node gets **150 virtual positions** on the ring.

```text
Physical Node 1
 ├── vnode-1
 ├── vnode-2
 ├── vnode-3
 ├── ...
 └── vnode-150
```

This gives a much more balanced distribution than placing each physical node only once.

---

#  2. Replication

Finding the primary isn't enough.

If we only have:

```text
Key  Redis #2
```

and Redis #2 dies:

```text
Key  ❌
```

So every key is written to:

```text
             ┌── PRIMARY
Key ─────────┤
             └── REPLICA
```

Current configuration:

```text
VIRTUAL_NODES_PER_PHYSICAL_NODE = 150
REPLICA_COUNT = 2
```

In practical terms, the project keeps **a primary and another physical copy** for each key.

### Write example

```text
SET user:42 "Hemant"

Hash Ring

Primary   Redis #2
Replica   Redis #3

Write to Redis #2
        +
Write to Redis #3

        ✅ Success
```

The write is synchronous.

That means the project does not simply say:

> "I wrote it to primary, hopefully the replica gets it."

Both configured targets must acknowledge the write for it to be considered successful.

---

#  3. What happens when Redis dies?

This is where the project gets interesting.

Suppose:

```text
user:42

Primary   Redis #2
Replica   Redis #3
```

Now Redis #2 crashes.

```text
Redis #1  🟢
Redis #2  🔴 DOWN
Redis #3  🟢
```

A read comes in:

```text
GET user:42
```

The client first knows:

```text
Primary = Redis #2
```

But that node is unavailable.

So it falls back to:

```text
Redis #3
```

And returns:

```text
"user:42"  "Hemant"
```

### In simple words:

> **Primary failed  try surviving replica  return the cached value.**

---

#  4. Health Monitoring

There is another problem.

If the system already knows Redis #2 is down, why keep waiting for Redis #2 on every request?

So I added a background health monitor.

It periodically performs:

```text
PING Redis #1  PONG 🟢
PING Redis #2  FAIL 🔴
PING Redis #3  PONG 🟢
```

But a single failed ping does not immediately mean:

> "This node is dead."

The monitor uses **failure and recovery thresholds**.

```text
Failure threshold

FAIL  FAIL  FAIL

   🔴 DEAD
```

Recovery works similarly:

```text
PONG  PONG  PONG

    🟢 ALIVE
```

This helps prevent the system from reacting aggressively to a temporary network problem.

---

#  One Important Design Decision

When a node dies, I **do not immediately remove it from the hash ring**.

Why?

Because removing it changes key ownership.

For example:

```text
Before failure:

user:42  Redis #2
```

If Redis #2 disappears from the ring:

```text
user:42  Redis #3
```

But Redis #3 may not have the data as the new owner.
That can turn a node failure into an unnecessary cache miss.
So I deliberately separate two concepts:

```text
HASH RING

Who owns the key?

HEALTH MONITOR

Who is currently alive?
```

The ring remains stable while health information influences the read path.
This is one of the most important design choices in the project.

---

#  5. Chaos Testing

Unit tests are useful.

But I wanted to answer a more realistic question:

> **"What actually happens if a Redis container disappears?"**

So Phase 5 adds a real chaos demonstration.

Run:

```bash
python scripts/chaos_demo.py
```

The script:

```text
1. Start 3 Redis containers

2. Write a key

3. Find its primary

4. Stop that Redis container 

5. Read the same key

6. Replica serves the value ✅

7. Health monitor detects failure

8. Read prefers healthy nodes

9. Restart Redis container 🔄

10. Health monitor detects recovery
```

This is a real container failure — not just a mocked exception.

---

#  Testing

The project currently has:

## **20 automated tests ✅**

They cover:

### Consistent Hashing
- deterministic routing
- key distribution
- bounded remapping
- node addition
- node removal

### Replication
- primary/replica selection
- synchronous writes
- partial write failures
- replica reads
- all-replica failure

### Health Monitoring
- failure thresholds
- recovery thresholds
- background monitoring
- health-aware reads

Run:

```bash
python -m pytest -v
```

---

#  Run It Locally

## Prerequisites

You'll need:

-  Python 3.10+
-  Docker Desktop
- Git

### 1⃣ Start Redis

```bash
docker compose up -d
```

Check the containers:

```bash
docker ps
```

You should have three Redis nodes running.
---

## 2⃣ Create Python environment

### Windows

```cmd
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

### Linux / macOS

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

---

#  Try the CLI

### Set a value

```bash
python src/cli.py set user:1 alice
```

### Get a value

```bash
python src/cli.py get user:1
```

### Delete a value

```bash
python src/cli.py delete user:1
```

### Check nodes

```bash
python src/cli.py status
```

### Find where a key lives

```bash
python src/cli.py which-nodes user:1
```

### Interactive mode

```bash
python src/cli.py repl
```

---

#  See the Failure Yourself

Start Redis:

```bash
docker compose up -d
```

Then:

```bash
python scripts/chaos_demo.py
```

Watch what happens when the primary Redis container is stopped.
This is probably the **best demo to run when explaining the project to someone**.

---

#  Project Structure

```text
distributed-cache/
│
├── src/
│   ├── cluster.py       # Main cache + replication + failover
│   ├── hashring.py      # Consistent hashing
│   ├── node.py          # Redis node wrapper
│   ├── health.py        # Health monitoring
│   ├── config.py        # Cluster configuration
│   ├── exceptions.py    # Custom exceptions
│   └── cli.py           # Command-line interface
│
├── tests/
│   ├── test_hashring.py
│   ├── test_cluster_replication.py
│   └── test_health.py
│
├── scripts/
│   ├── demo.py
│   └── chaos_demo.py
│
├── .github/
│   └── workflows/
│       └── tests.yml
│
├── docker-compose.yml
├── requirements.txt
└── README.md
```

---

# 🔄 How the Whole System Works

If you remember only one diagram, remember this:

```text
                 ┌───────────────┐
                 │   Application │
                 └───────┬───────┘
                         │
                         ▼
                ┌─────────────────┐
                │ Consistent Hash │
                └────────┬────────┘
                         │
              ┌──────────┴──────────┐
              ▼                     ▼
          PRIMARY                REPLICA
              │                     │
              └──────────┬──────────┘
                         │
                         ▼
                 ┌──────────────┐
                 │ Redis Nodes  │
                 └──────┬───────┘
                        │
                        ▼
                Health Monitoring
                        │
                 ┌──────┴──────┐
                 │             │
                🟢            🔴
              Healthy         Failed
                                │
                                ▼
                         Read Failover
                                │
                                ▼
                         Healthy Replica
```

---

#  Engineering Trade-offs

| Decision | 👍 Benefit | ⚠ Trade-off |
|---|---|---|
| Consistent hashing | Less key movement | More routing logic |
| Virtual nodes | Better distribution | More ring entries |
| Synchronous replication | Stronger write durability across configured copies | Higher write latency |
| Read failover | Better availability | More complex read path |
| Health monitoring | Avoids repeatedly hitting dead nodes | Health can briefly lag reality |
| Stable hash ring | Avoids incorrect ownership changes | No automatic rebalancing |
| Explicit partial-write error | Failure is visible | No automatic rollback |

---

#  What This Project Does NOT Claim

This project is intentionally focused.
It does **not** currently implement:

- ❌ Redis Cluster
- ❌ automatic data rebalancing
- ❌ quorum writes
- ❌ leader election
- ❌ consensus
- ❌ automatic replica repair
- ❌ multi-region replication
- ❌ distributed transactions

And that's intentional.

The goal was to understand and implement the core ideas behind:

> **sharding + replication + health detection + failover**

---

#  What's Next?
Possible next phases:
```text
Phase 6

REST API

FastAPI

Phase 7

Quorum Writes

Phase 8

Replica Repair

Phase 9

Automatic Rebalancing

Phase 10

Prometheus Metrics
   +
Tracing

Phase 11

Kubernetes Deployment
```

---

#  How I Explain This Project in an Interview

### "What did you build?"

> **I built a distributed cache layer in Python over three independent Redis nodes. I implemented consistent hashing to decide where keys live, synchronous replication to keep another copy available, and health-aware read failover so a read can continue when the primary node goes down. I also added a background health monitor and a Docker-based chaos test that actually stops a Redis container to verify the failover behavior.**

### "Why consistent hashing?"

> **Because with modulo hashing, adding or removing a node can remap a large number of keys. Consistent hashing limits the amount of key movement, which makes scaling the cache less disruptive.**

### "What happens if the primary goes down?"

> **The key still has a replica. The read path detects that the primary is unavailable and tries the surviving replica. The health monitor then records the failed node so future reads don't repeatedly wait on that node.**

### "Why don't you remove the failed node from the hash ring?"

> **Because changing ownership without rebalancing data could cause a cache miss. I keep the ring stable and use health information separately for failover.**

---

#  Key Takeaway

This project started with a simple question:

> **"What happens when my Redis node dies?"**

And evolved into:

```text
       DISTRIBUTE

    Consistent Hashing

       REPLICATE

    Primary + Replica

       MONITOR

     Health Checks

        DETECT

      Node Failure

       FAIL OVER

    Surviving Replica

        RECOVER
```

The goal wasn't to build another Redis.
The goal was to **understand distributed caching by building the important pieces myself — and then deliberately breaking the system to see if it survives.** 

---

## 👨‍💻 Built With

**Python** · **Redis** · **Docker Compose** · **Pytest** · **GitHub Actions**
If you found this project useful, feel free to  the repository and explore the implementation.
