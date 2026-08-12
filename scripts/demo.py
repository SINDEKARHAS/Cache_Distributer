"""
Run this AFTER `docker compose up -d`.

Demonstrates:
  1. Keys get replicated across REPLICA_COUNT physical Redis nodes
  2. set/get works through the routing + replication layer
  3. which_nodes() shows you the primary + replica(s) for any key
  4. Stop one of the containers this key lives on
     (`docker stop cache-node-2`, say) and re-run this script -- get()
     still succeeds because it fails over to the surviving replica. That's
     the thing a plain single-Redis setup can't show you.
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from cluster import ClusterClient
from exceptions import ReplicationWriteError

def main():
    cache = ClusterClient()

    print("Cluster status (ping each node):")
    for node_id, alive in cache.cluster_status().items():
        print(f"  {node_id}: {'UP' if alive else 'DOWN'}")
    print()

    print(f"Writing 12 sample keys (replica_count={cache.replica_count}):")
    distribution = {}
    for i in range(12):
        key = f"user:{i}"
        value = f"value-{i}"
        try:
            cache.set(key, value)
        except ReplicationWriteError as e:
            print(f"  {key:12s} -> PARTIAL WRITE: ok on {e.succeeded}, failed on {e.failed}")
            continue
        nodes = cache.which_nodes(key)
        distribution.setdefault(nodes[0], []).append(key)
        print(f"  {key:12s} -> primary={nodes[0]}, replicas={nodes[1:]}")
    print()

    print("Primary-node distribution summary:")
    for node, keys in distribution.items():
        print(f"  {node}: {len(keys)} keys -> {keys}")
    print()

    print("Reading back user:5:", cache.get("user:5"))
    print()
    print("To see failover in action: `docker stop` whichever node owns")
    print("user:5 above, then re-run this script -- the read still works.")

if __name__ == "__main__":
    main()
