"""
Consistent hashing ring.

Why consistent hashing instead of key % num_nodes:
  With naive modulo hashing, adding/removing ONE node remaps almost every
  key (cache stampede). Consistent hashing bounds the remap to ~1/N of keys.

How it works:
  1. Hash each physical node into several points on a circular keyspace
     (0 to 2^32-1) -- these are "virtual nodes." More virtual nodes per
     physical node = more even distribution, because a single physical
     node's bad luck (few points landing close together) gets averaged out.
  2. To find which node owns a key: hash the key, then walk clockwise
     around the ring to the first virtual node point >= the key's hash.
  3. bisect gives us O(log N) lookup instead of O(N) linear scan.
"""

import bisect
import hashlib
from typing import List, Dict


def _hash(key: str) -> int:
    """Hash a string to a 32-bit integer point on the ring."""
    digest = hashlib.md5(key.encode("utf-8")).hexdigest()
    return int(digest[:8], 16)  # take first 8 hex chars = 32 bits


class ConsistentHashRing:
    def __init__(self, nodes: List[str], virtual_nodes: int = 150):
        """
        nodes: list of physical node identifiers, e.g. ["node-1", "node-2"]
        virtual_nodes: how many ring points to create per physical node
        """
        self.virtual_nodes = virtual_nodes
        self._ring: Dict[int, str] = {}   # ring position -> physical node id
        self._sorted_points: List[int] = []  # sorted ring positions, for bisect
        self._nodes = set()

        for node in nodes:
            self.add_node(node)

    def add_node(self, node: str) -> None:
        """Add a physical node to the ring. Only ~1/N of existing keys move."""
        if node in self._nodes:
            return
        self._nodes.add(node)
        for i in range(self.virtual_nodes):
            point = _hash(f"{node}#vn{i}")
            self._ring[point] = node
            bisect.insort(self._sorted_points, point)

    def remove_node(self, node: str) -> None:
        """Remove a physical node (e.g. on failure). Its keys move to neighbors."""
        if node not in self._nodes:
            return
        self._nodes.discard(node)
        for i in range(self.virtual_nodes):
            point = _hash(f"{node}#vn{i}")
            if point in self._ring:
                del self._ring[point]
                idx = bisect.bisect_left(self._sorted_points, point)
                if idx < len(self._sorted_points) and self._sorted_points[idx] == point:
                    self._sorted_points.pop(idx)

    def get_node(self, key: str) -> str:
        """Return the physical node responsible for this key."""
        if not self._ring:
            raise RuntimeError("Hash ring is empty -- no nodes available")

        point = _hash(key)
        idx = bisect.bisect(self._sorted_points, point)
        if idx == len(self._sorted_points):
            idx = 0  # wrap around the ring
        return self._ring[self._sorted_points[idx]]

    def get_nodes_for_replication(self, key: str, replica_count: int) -> List[str]:
        """
        Return `replica_count` DISTINCT physical nodes for a key, walking
        clockwise from the key's primary position. Used in Phase 3 for
        writing replicas. Returns fewer than replica_count if not enough
        distinct physical nodes exist.
        """
        if not self._ring:
            raise RuntimeError("Hash ring is empty -- no nodes available")

        point = _hash(key)
        idx = bisect.bisect(self._sorted_points, point)
        seen = []
        n = len(self._sorted_points)
        for i in range(n):
            candidate = self._ring[self._sorted_points[(idx + i) % n]]
            if candidate not in seen:
                seen.append(candidate)
            if len(seen) == replica_count:
                break
        return seen

    @property
    def nodes(self) -> List[str]:
        return list(self._nodes)
