"""
These tests prove the two properties that make consistent hashing worth
using over key % N:
  1. Same key always maps to same node (determinism)
  2. Adding/removing a node only remaps ~1/N of keys, not ~(N-1)/N
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from hashring import ConsistentHashRing


def test_deterministic_routing():
    ring = ConsistentHashRing(["node-1", "node-2", "node-3"], virtual_nodes=100)
    key = "user:42"
    node_a = ring.get_node(key)
    node_b = ring.get_node(key)
    assert node_a == node_b


def test_distribution_is_reasonably_even():
    ring = ConsistentHashRing(["node-1", "node-2", "node-3"], virtual_nodes=150)
    counts = {"node-1": 0, "node-2": 0, "node-3": 0}
    num_keys = 3000

    for i in range(num_keys):
        node = ring.get_node(f"key-{i}")
        counts[node] += 1

    # With 150 virtual nodes per physical node, expect roughly num_keys/3
    # per node. Allow +/-25% slack -- this is probabilistic, not exact.
    expected = num_keys / 3
    for node, count in counts.items():
        assert abs(count - expected) < expected * 0.25, (
            f"{node} got {count} keys, expected ~{expected}"
        )


def test_adding_node_remaps_bounded_fraction_of_keys():
    ring = ConsistentHashRing(["node-1", "node-2", "node-3"], virtual_nodes=150)
    num_keys = 2000
    keys = [f"key-{i}" for i in range(num_keys)]

    before = {k: ring.get_node(k) for k in keys}
    ring.add_node("node-4")
    after = {k: ring.get_node(k) for k in keys}

    moved = sum(1 for k in keys if before[k] != after[k])
    moved_fraction = moved / num_keys

    # Naive modulo hashing would remap ~75% of keys when going 3->4 nodes.
    # Consistent hashing should remap roughly 1/4 (~25%), with some slack.
    assert moved_fraction < 0.40, (
        f"Expected bounded remap (~25%), got {moved_fraction:.1%} -- "
        "ring is not behaving like consistent hashing"
    )


def test_removing_node_only_affects_its_own_keys():
    ring = ConsistentHashRing(["node-1", "node-2", "node-3", "node-4"], virtual_nodes=150)
    num_keys = 2000
    keys = [f"key-{i}" for i in range(num_keys)]

    before = {k: ring.get_node(k) for k in keys}
    ring.remove_node("node-4")
    after = {k: ring.get_node(k) for k in keys}

    # Every key that moved must have been owned by node-4 before removal.
    for k in keys:
        if before[k] != after[k]:
            assert before[k] == "node-4", (
                f"Key {k} moved from {before[k]} to {after[k]}, but "
                "node-4 was removed -- unrelated node's keys shouldn't move"
            )


def test_replication_returns_distinct_nodes():
    ring = ConsistentHashRing(["node-1", "node-2", "node-3"], virtual_nodes=150)
    replicas = ring.get_nodes_for_replication("user:42", replica_count=2)
    assert len(replicas) == 2
    assert len(set(replicas)) == 2  # must be distinct physical nodes
