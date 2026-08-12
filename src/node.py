"""
Wraps one physical Redis connection. Deliberately thin -- this is NOT where
distribution logic lives (that's hashring.py + cluster.py). This file only
knows how to talk to ONE node.
"""

import redis

from exceptions import NodeUnavailableError


class NodeClient:
    def __init__(self, node_id: str, host: str, port: int, socket_timeout: float = 1.0):
        self.node_id = node_id
        self.host = host
        self.port = port
        self._conn = redis.Redis(
            host=host,
            port=port,
            socket_timeout=socket_timeout,
            socket_connect_timeout=socket_timeout,
            decode_responses=True,
        )

    def get(self, key: str):
        try:
            return self._conn.get(key)
        except redis.exceptions.RedisError as e:
            raise NodeUnavailableError(self.node_id, e) from e

    def set(self, key: str, value: str, ex: int = None):
        try:
            return self._conn.set(key, value, ex=ex)
        except redis.exceptions.RedisError as e:
            raise NodeUnavailableError(self.node_id, e) from e

    def delete(self, key: str):
        try:
            return self._conn.delete(key)
        except redis.exceptions.RedisError as e:
            raise NodeUnavailableError(self.node_id, e) from e

    def ping(self) -> bool:
        """Used by health.py in Phase 4. Returns False instead of raising."""
        try:
            return self._conn.ping()
        except redis.exceptions.RedisError:
            return False

    def __repr__(self):
        return f"NodeClient({self.node_id} @ {self.host}:{self.port})"
