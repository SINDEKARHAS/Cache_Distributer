"""
Automated chaos demo (Phase 5).

Requires: `docker compose up -d` already run, and the `docker` CLI
reachable from wherever you run this script. This is NOT run in CI (CI
has no Redis containers) -- it's meant to be run by hand against a live
docker-compose stack.

What it does:
  1. Write a set of keys through ClusterClient with health checks enabled.
  2. Pick a key, find which container is its primary.
  3. `docker stop` that container -- simulating a real node failure.
  4. Immediately read the key again. This should succeed via Phase 3's
     per-call failover even before the health monitor has noticed.
  5. Wait for the health monitor to mark the node dead (a few check
     intervals), then read again -- this read should skip the dead
     primary entirely instead of paying its socket timeout, which you can
     see by comparing timing against step 4.
  6. `docker start` the container back up, wait for the health monitor to
     mark it alive again, and leave the stack in the state it started in.

This intentionally does NOT test what happens if you kill MORE nodes than
REPLICA_COUNT - 1 (e.g. both replicas for a key). That's a real gap: with
REPLICA_COUNT=2, killing 2 of 3 nodes can and will make some keys
completely unavailable. Documenting this rather than hiding it -- run
`docker stop` on two containers at once and watch cache.get() eventually
raise NodeUnavailableError for keys that lived on both.
"""

import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from cluster import ClusterClient
from exceptions import NodeUnavailableError

# Matches docker-compose.yml container_name fields.
NODE_TO_CONTAINER = {
    "node-1": "cache-node-1",
    "node-2": "cache-node-2",
    "node-3": "cache-node-3",
}

HEALTH_CHECK_INTERVAL = 1.0
FAILURE_THRESHOLD = 2  # matches health.NodeHealthMonitor default-ish; kept explicit here


def docker(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True)


def require_docker():
    result = docker("ps")
    if result.returncode != 0:
        print("error: `docker` CLI not usable from this environment.", file=sys.stderr)
        print("This demo needs local Docker access with `docker compose up -d` already run.", file=sys.stderr)
        print(f"docker ps stderr: {result.stderr.strip()}", file=sys.stderr)
        sys.exit(1)


def main():
    require_docker()

    cache = ClusterClient(
        enable_health_checks=True,
        health_check_interval=HEALTH_CHECK_INTERVAL,
    )

    try:
        key, value = "chaos:demo", "still-here"
        print(f"Writing {key!r}...")
        cache.set(key, value)

        primary_id = cache.which_nodes(key)[0]
        container = NODE_TO_CONTAINER[primary_id]
        print(f"Primary for {key!r} is {primary_id} ({container})")

        print(f"\nStopping {container} to simulate a node failure...")
        docker("stop", container)

        t0 = time.monotonic()
        result = cache.get(key)
        elapsed_immediate = time.monotonic() - t0
        assert result == value, f"expected {value!r}, got {result!r}"
        print(f"Read still succeeded via per-call failover ({elapsed_immediate:.2f}s -- "
              f"pays the primary's socket timeout since health monitor hasn't caught up yet)")

        wait_s = HEALTH_CHECK_INTERVAL * (FAILURE_THRESHOLD + 1)
        print(f"\nWaiting {wait_s:.0f}s for the health monitor to mark {primary_id} dead...")
        time.sleep(wait_s)
        assert cache.health.is_dead(primary_id), (
            f"expected health monitor to mark {primary_id} dead by now"
        )
        print(f"Health monitor confirms {primary_id} is dead")

        t0 = time.monotonic()
        result = cache.get(key)
        elapsed_health_aware = time.monotonic() - t0
        assert result == value, f"expected {value!r}, got {result!r}"
        print(f"Read succeeded again ({elapsed_health_aware:.2f}s -- should be noticeably "
              f"faster than the first read, since it skipped the dead primary)")

        print(f"\nRestarting {container}...")
        docker("start", container)

        wait_s = HEALTH_CHECK_INTERVAL * (2 + 1)  # recovery_threshold default is 2
        print(f"Waiting {wait_s:.0f}s for the health monitor to mark {primary_id} alive again...")
        time.sleep(wait_s)
        if cache.health.is_dead(primary_id):
            print(f"warning: {primary_id} still marked dead -- container may need more time to accept connections")
        else:
            print(f"Health monitor confirms {primary_id} is alive again")

        print("\nDone. Cluster left in its original (all nodes up) state.")

    except NodeUnavailableError as e:
        print(f"\nunexpected: {e}", file=sys.stderr)
        print("(this happens if more than REPLICA_COUNT-1 nodes for this key are down)", file=sys.stderr)
        sys.exit(1)
    finally:
        cache.close()


if __name__ == "__main__":
    main()
