"""
Central topology config. Add/remove entries here to grow or shrink the
cluster -- this is the ONLY file that needs to change to add a node.
"""

NODES = [
    {"id": "node-1", "host": "localhost", "port": 6379},
    {"id": "node-2", "host": "localhost", "port": 6380},
    {"id": "node-3", "host": "localhost", "port": 6381},
]

# Number of virtual nodes per physical node on the hash ring.
# Higher = more even key distribution, more memory/CPU for ring lookups.
# 100-200 is a common real-world range (Cassandra/Dynamo use similar values).
VIRTUAL_NODES_PER_PHYSICAL_NODE = 150

# How many distinct physical nodes each key is written to (Phase 3).
# 2 means "1 primary + 1 replica". Must be <= len(NODES). Writes are
# synchronous to all REPLICA_COUNT nodes -- see cluster.py docstring for
# what that trades off.
REPLICA_COUNT = 2
