"""
ClusterClient: the public API of the cache system.

Phase 3 scope (replication + read failover):
  - Route each key to REPLICA_COUNT distinct nodes via consistent hashing
    (ring.get_nodes_for_replication). The first node returned is the
    "primary" for that key -- it's just the first stop on the ring, there's
    no election involved.
  - Writes (set/delete) are SYNCHRONOUS to every replica. A write only
    returns success if it reached ALL of them. This is a deliberate
    consistency-over-latency choice: every replica that's up has the same
    data after a successful write. The cost is (a) write latency is bounded
    by the slowest replica, not the fastest, and (b) if even one replica is
    down, the write raises ReplicationWriteError -- this does NOT let you
    write "as many replicas as are currently alive". Quorum writes would
    relax that; not implemented here.
  - Reads try nodes in order and fall over to the next one if a node is
    unreachable. Phase 4 (below) changes what "in order" means but not this
    fallback mechanism itself.

Phase 4 scope (health-aware read ordering):
  - Optionally takes a NodeHealthMonitor (src/health.py). When present,
    _clients_for_key() reorders the replica list so nodes NOT currently
    known-dead come first, using a stable sort so relative order among
    equally-healthy nodes is unchanged. This does NOT mutate the ring and
    does NOT change which physical nodes are eligible for a key -- it only
    changes which one gets tried first, so a read against a key whose
    primary is known-dead skips straight to a replica instead of paying a
    socket timeout against the dead primary first. See src/health.py's
    docstring for why this project deliberately does NOT remove dead nodes
    from the ring (no rebalancing exists, so that would silently route
    reads to nodes that never held the data).
  - Health checks are opt-in (enable_health_checks=False by default) so
    existing callers/tests that don't want a background thread are
    unaffected.

Usage:
    from cluster import ClusterClient
    cache = ClusterClient()
    cache.set("user:123", "alice")   # written to primary + replica(s)
    cache.get("user:123")            # read from primary, falls back on failure
    cache.close()                    # stop health-check thread if enabled
"""

import logging
from typing import Dict, List, Optional

from hashring import ConsistentHashRing
from node import NodeClient
from health import NodeHealthMonitor
from exceptions import NodeUnavailableError, ReplicationWriteError
import config

logger = logging.getLogger(__name__)


class ClusterClient:
    def __init__(
        self,
        nodes_config=None,
        virtual_nodes=None,
        replica_count=None,
        enable_health_checks: bool = False,
        health_check_interval: float = 2.0,
    ):
        nodes_config = nodes_config or config.NODES
        virtual_nodes = virtual_nodes or config.VIRTUAL_NODES_PER_PHYSICAL_NODE
        self.replica_count = replica_count or config.REPLICA_COUNT

        self._node_clients: Dict[str, NodeClient] = {}
        for n in nodes_config:
            self._node_clients[n["id"]] = NodeClient(n["id"], n["host"], n["port"])

        if self.replica_count > len(self._node_clients):
            raise ValueError(
                f"REPLICA_COUNT ({self.replica_count}) can't exceed the number "
                f"of nodes ({len(self._node_clients)})"
            )

        node_ids = list(self._node_clients.keys())
        self.ring = ConsistentHashRing(node_ids, virtual_nodes=virtual_nodes)

        self.health: Optional[NodeHealthMonitor] = None
        if enable_health_checks:
            self.health = NodeHealthMonitor(self._node_clients, interval=health_check_interval)
            self.health.start()

    def _clients_for_key(self, key: str) -> List[NodeClient]:
        """Ordered list of NodeClients for this key. Ring order (primary
        first, then replicas) is the base order; if health checks are
        enabled, nodes currently known-dead are moved to the end via a
        stable sort -- everything else keeps its relative position."""
        node_ids = self.ring.get_nodes_for_replication(key, self.replica_count)
        clients = [self._node_clients[nid] for nid in node_ids]

        if self.health is not None:
            dead = self.health.dead_nodes()
            clients.sort(key=lambda c: c.node_id in dead)

        return clients

    def set(self, key: str, value: str, ex: int = None):
        """Write to every replica synchronously. Raises
        ReplicationWriteError if any replica fails -- see class docstring
        for why this is 'all-or-error', not 'all-or-nothing'. Attempts
        every target node regardless of known health status, since a
        known-dead node may have recovered and skipping it risks silently
        under-replicating a write."""
        clients = self._clients_for_key(key)
        succeeded, failed = [], []
        for client in clients:
            try:
                client.set(key, value, ex=ex)
                succeeded.append(client.node_id)
            except NodeUnavailableError as e:
                logger.warning("set(%r) failed on %s: %s", key, client.node_id, e)
                failed.append(client.node_id)

        if failed:
            raise ReplicationWriteError(key, succeeded, failed)
        return True

    def get(self, key: str):
        """Read from the first client in health-aware order; fail over to
        the next one if it's unreachable. Raises NodeUnavailableError only
        if every replica for this key is down."""
        clients = self._clients_for_key(key)
        last_error = None
        for client in clients:
            try:
                return client.get(key)
            except NodeUnavailableError as e:
                logger.warning("get(%r) failed on %s, trying next replica: %s", key, client.node_id, e)
                last_error = e
        raise last_error

    def delete(self, key: str):
        """Same synchronous-to-all-replicas contract as set()."""
        clients = self._clients_for_key(key)
        succeeded, failed = [], []
        for client in clients:
            try:
                client.delete(key)
                succeeded.append(client.node_id)
            except NodeUnavailableError as e:
                logger.warning("delete(%r) failed on %s: %s", key, client.node_id, e)
                failed.append(client.node_id)

        if failed:
            raise ReplicationWriteError(key, succeeded, failed)
        return True

    def which_nodes(self, key: str) -> List[str]:
        """Debug helper: which physical nodes (ring order, primary first)
        own this key right now. Does not reflect health-aware reordering --
        use cluster_status() / self.health for liveness."""
        return self.ring.get_nodes_for_replication(key, self.replica_count)

    def cluster_status(self) -> Dict[str, bool]:
        """Ping every node right now (independent of any background health
        monitor). Returns {node_id: is_alive}."""
        return {node_id: nc.ping() for node_id, nc in self._node_clients.items()}

    def close(self) -> None:
        """Stop the background health-check thread, if one is running."""
        if self.health is not None:
            self.health.stop()
