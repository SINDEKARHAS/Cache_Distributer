"""
Tests for Phase 3: synchronous replication on write, failover on read.

These mock NodeClient rather than talking to real Redis containers --
same philosophy as test_hashring.py: prove the routing/replication LOGIC
is correct without needing Docker running. Whether redis-py itself works
is redis-py's problem, not ours.
"""

import sys
import os
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from cluster import ClusterClient
from exceptions import NodeUnavailableError, ReplicationWriteError
from health import NodeHealthMonitor

NODES_CONFIG = [
    {"id": "node-1", "host": "localhost", "port": 6379},
    {"id": "node-2", "host": "localhost", "port": 6380},
    {"id": "node-3", "host": "localhost", "port": 6381},
]


def _make_cluster(replica_count=2):
    cache = ClusterClient(nodes_config=NODES_CONFIG, replica_count=replica_count)
    # Replace every NodeClient with a MagicMock so no real network call happens.
    for node_id in list(cache._node_clients.keys()):
        mock = MagicMock()
        mock.node_id = node_id
        cache._node_clients[node_id] = mock
    return cache


def test_set_writes_to_all_replicas():
    cache = _make_cluster(replica_count=2)
    key = "user:1"
    nodes = cache.which_nodes(key)

    cache.set(key, "alice")

    for node_id in nodes:
        cache._node_clients[node_id].set.assert_called_once_with(key, "alice", ex=None)


def test_set_raises_on_partial_failure_but_still_writes_survivors():
    cache = _make_cluster(replica_count=2)
    key = "user:1"
    primary_id, replica_id = cache.which_nodes(key)

    # Replica is down.
    cache._node_clients[replica_id].set.side_effect = NodeUnavailableError(
        replica_id, ConnectionError("refused")
    )

    try:
        cache.set(key, "alice")
        assert False, "expected ReplicationWriteError"
    except ReplicationWriteError as e:
        assert e.succeeded == [primary_id]
        assert e.failed == [replica_id]

    # The primary write still happened, even though the overall call raised.
    cache._node_clients[primary_id].set.assert_called_once()


def test_get_reads_primary_when_healthy():
    cache = _make_cluster(replica_count=2)
    key = "user:1"
    primary_id, replica_id = cache.which_nodes(key)
    cache._node_clients[primary_id].get.return_value = "alice"

    result = cache.get(key)

    assert result == "alice"
    cache._node_clients[primary_id].get.assert_called_once_with(key)
    cache._node_clients[replica_id].get.assert_not_called()


def test_get_fails_over_to_replica_when_primary_down():
    cache = _make_cluster(replica_count=2)
    key = "user:1"
    primary_id, replica_id = cache.which_nodes(key)

    cache._node_clients[primary_id].get.side_effect = NodeUnavailableError(
        primary_id, ConnectionError("refused")
    )
    cache._node_clients[replica_id].get.return_value = "alice"

    result = cache.get(key)

    assert result == "alice"
    cache._node_clients[replica_id].get.assert_called_once_with(key)


def test_get_raises_when_all_replicas_down():
    cache = _make_cluster(replica_count=2)
    key = "user:1"
    primary_id, replica_id = cache.which_nodes(key)

    for node_id in (primary_id, replica_id):
        cache._node_clients[node_id].get.side_effect = NodeUnavailableError(
            node_id, ConnectionError("refused")
        )

    try:
        cache.get(key)
        assert False, "expected NodeUnavailableError"
    except NodeUnavailableError:
        pass


def test_replica_count_cannot_exceed_node_count():
    try:
        ClusterClient(nodes_config=NODES_CONFIG, replica_count=5)
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_get_skips_known_dead_primary_without_calling_it():
    """With health checks enabled and the primary marked dead, get()
    should go straight to the replica instead of calling (and paying a
    timeout on) the dead primary at all."""
    cache = _make_cluster(replica_count=2)
    key = "user:1"
    primary_id, replica_id = cache.which_nodes(key)
    cache._node_clients[replica_id].get.return_value = "alice"

    # Manually construct a health monitor over the same node dict and mark
    # the primary dead, without going through a background thread.
    cache.health = NodeHealthMonitor(cache._node_clients, failure_threshold=1)
    cache._node_clients[primary_id].ping.return_value = False
    cache._node_clients[replica_id].ping.return_value = True
    cache.health.check_once()
    assert cache.health.is_dead(primary_id)

    result = cache.get(key)

    assert result == "alice"
    cache._node_clients[primary_id].get.assert_not_called()
    cache._node_clients[replica_id].get.assert_called_once_with(key)


def test_write_still_attempts_known_dead_node():
    """Writes must still be attempted against a known-dead node -- it may
    have recovered, and skipping it would silently under-replicate."""
    cache = _make_cluster(replica_count=2)
    key = "user:1"
    primary_id, replica_id = cache.which_nodes(key)

    cache.health = NodeHealthMonitor(cache._node_clients, failure_threshold=1)
    cache._node_clients[primary_id].ping.return_value = False
    cache._node_clients[replica_id].ping.return_value = True
    cache.health.check_once()
    assert cache.health.is_dead(primary_id)

    cache.set(key, "alice")

    cache._node_clients[primary_id].set.assert_called_once_with(key, "alice", ex=None)
    cache._node_clients[replica_id].set.assert_called_once_with(key, "alice", ex=None)


def test_which_nodes_unaffected_by_health_status():
    """which_nodes() reports ring topology, not health-aware read order --
    it should not silently change when a node is marked dead."""
    cache = _make_cluster(replica_count=2)
    key = "user:1"
    before = cache.which_nodes(key)

    cache.health = NodeHealthMonitor(cache._node_clients, failure_threshold=1)
    cache._node_clients[before[0]].ping.return_value = False
    cache.health.check_once()

    after = cache.which_nodes(key)
    assert before == after
