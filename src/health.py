"""
Background health checking for physical nodes.

WHY THIS DOESN'T DO WHAT "removes dead ones from the ring" LITERALLY SAYS:

The original Phase 4 spec was "background thread pings nodes, removes dead
ones from the ring, routes reads to surviving replicas." That's not safe to
implement literally in this codebase, and building it that way would be a
bug, not a feature. Here's why:

  ring.remove_node(node_id) doesn't just stop routing NEW writes to that
  node -- it recomputes ring.get_nodes_for_replication() for every key that
  node used to own. Since there's no rebalancing (data never moves between
  nodes), the new primary/replica set for those keys points at physical
  nodes that never received a copy of that data. A read would "succeed"
  (no exception) and return None, or worse, look like a legitimate cache
  miss -- silent data loss dressed up as normal behavior. That is a worse
  failure mode than what Phase 3 already has (an exception you can see and
  handle), not an improvement.

  Fixing this properly needs rebalancing (copy data to new owners before
  removal) or, more realistically here, quorum writes + a repair process --
  neither of which exists in this codebase.

WHAT THIS DOES INSTEAD:

  Tracks per-node liveness as metadata, separate from the ring. The ring's
  key -> [primary, replica, ...] mapping never changes. ClusterClient uses
  this metadata to REORDER the (still-correct, still-stable) replica list
  it already computes, trying known-alive nodes first. The value over
  Phase 3's per-call failover: Phase 3 already recovers from a dead
  primary, but pays a full socket timeout doing it, on every single read,
  forever, until someone manually fixes the config. This lets a read skip
  straight to a known-alive replica instead.

  Flapping protection: a node needs `failure_threshold` consecutive failed
  pings to be marked dead, and `recovery_threshold` consecutive successful
  pings to be marked alive again, so one dropped packet doesn't reorder
  routing and one lucky ping doesn't un-mark a genuinely flaky node.
"""

import logging
import threading
from typing import Dict, Set

logger = logging.getLogger(__name__)


class NodeHealthMonitor:
    def __init__(
        self,
        node_clients: Dict[str, "NodeClient"],
        interval: float = 2.0,
        failure_threshold: int = 2,
        recovery_threshold: int = 2,
    ):
        """
        node_clients: {node_id: NodeClient} -- kept by reference, not
            copied, so if the caller swaps entries in this dict (as tests
            do to inject mocks) the monitor sees the swap too.
        interval: seconds between health check rounds when run via start()
        failure_threshold: consecutive failed pings before marking dead
        recovery_threshold: consecutive successful pings before marking a
            dead node alive again
        """
        self._node_clients = node_clients
        self.interval = interval
        self.failure_threshold = failure_threshold
        self.recovery_threshold = recovery_threshold

        self._lock = threading.Lock()
        self._consecutive_fail = {nid: 0 for nid in node_clients}
        self._consecutive_ok = {nid: 0 for nid in node_clients}
        self._dead: Set[str] = set()

        self._thread = None
        self._stop_event = threading.Event()

    def check_once(self) -> None:
        """Ping every node once and update liveness state. Public and
        synchronous on purpose -- tests, and any caller that doesn't want
        a background thread, can drive this deterministically instead of
        racing real wall-clock timing."""
        for node_id, client in self._node_clients.items():
            alive = client.ping()
            with self._lock:
                if alive:
                    self._consecutive_ok[node_id] += 1
                    self._consecutive_fail[node_id] = 0
                    if node_id in self._dead and self._consecutive_ok[node_id] >= self.recovery_threshold:
                        self._dead.discard(node_id)
                        logger.warning("node %s recovered (%d consecutive ok), marking alive",
                                       node_id, self._consecutive_ok[node_id])
                else:
                    self._consecutive_fail[node_id] += 1
                    self._consecutive_ok[node_id] = 0
                    if node_id not in self._dead and self._consecutive_fail[node_id] >= self.failure_threshold:
                        self._dead.add(node_id)
                        logger.warning("node %s failed %d consecutive checks, marking dead",
                                       node_id, self._consecutive_fail[node_id])

    def is_dead(self, node_id: str) -> bool:
        with self._lock:
            return node_id in self._dead

    def dead_nodes(self) -> Set[str]:
        with self._lock:
            return set(self._dead)

    def start(self) -> None:
        """Run check_once() in a background thread every `interval`
        seconds. Idempotent -- calling start() twice is a no-op."""
        if self._thread is not None:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.check_once()
            except Exception:
                logger.exception("health check round failed unexpectedly")
            self._stop_event.wait(self.interval)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=self.interval + 1)
            self._thread = None
