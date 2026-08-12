"""
Project-specific exceptions.

Kept separate from node.py / cluster.py so callers can import just the
error types without pulling in redis-py.
"""


class NodeUnavailableError(Exception):
    """Raised when a single physical node can't be reached (timeout,
    connection refused, etc). Callers use this to decide whether to fail
    over to another node."""

    def __init__(self, node_id: str, original: Exception):
        self.node_id = node_id
        self.original = original
        super().__init__(f"node {node_id!r} unavailable: {original!r}")


class ReplicationWriteError(Exception):
    """Raised when a write doesn't reach all target replicas.

    Phase 3 uses synchronous replication: a write is only considered
    successful if it reaches every replica. If some replicas succeeded and
    others didn't, this exception reports both lists so the caller (and
    logs) can see the partial state -- the data is NOT rolled back on the
    replicas that did succeed. That's a real limitation: Phase 3 gives you
    "all-or-error", not "all-or-nothing". True atomicity across nodes would
    need two-phase commit or similar, which is out of scope here.
    """

    def __init__(self, key: str, succeeded: list, failed: list):
        self.key = key
        self.succeeded = succeeded
        self.failed = failed
        super().__init__(
            f"write for key {key!r} succeeded on {succeeded} but failed on "
            f"{failed} -- data is now inconsistent across replicas"
        )
