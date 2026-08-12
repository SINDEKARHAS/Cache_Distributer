"""
Tests for src/health.py. All driven via check_once() rather than start()'s
background thread, so these are deterministic and don't race wall-clock
timing.
"""

import sys
import os
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from health import NodeHealthMonitor


def _mock_clients(ids):
    clients = {}
    for nid in ids:
        m = MagicMock()
        m.node_id = nid
        clients[nid] = m
    return clients


def test_stays_alive_below_failure_threshold():
    clients = _mock_clients(["a", "b"])
    clients["a"].ping.return_value = False
    clients["b"].ping.return_value = True
    monitor = NodeHealthMonitor(clients, failure_threshold=2, recovery_threshold=2)

    monitor.check_once()  # 1st failure for "a" -- threshold is 2, not dead yet

    assert not monitor.is_dead("a")
    assert not monitor.is_dead("b")


def test_marks_dead_after_consecutive_failures():
    clients = _mock_clients(["a", "b"])
    clients["a"].ping.return_value = False
    clients["b"].ping.return_value = True
    monitor = NodeHealthMonitor(clients, failure_threshold=2, recovery_threshold=2)

    monitor.check_once()
    monitor.check_once()  # 2nd consecutive failure -- crosses threshold

    assert monitor.is_dead("a")
    assert not monitor.is_dead("b")


def test_does_not_flap_on_single_recovery_ping():
    clients = _mock_clients(["a"])
    clients["a"].ping.return_value = False
    monitor = NodeHealthMonitor(clients, failure_threshold=1, recovery_threshold=2)
    monitor.check_once()
    assert monitor.is_dead("a")

    clients["a"].ping.return_value = True
    monitor.check_once()
    assert monitor.is_dead("a"), "one good ping shouldn't clear dead status when recovery_threshold=2"

    monitor.check_once()
    assert not monitor.is_dead("a"), "second consecutive good ping should clear dead status"


def test_single_failure_resets_recovery_progress():
    clients = _mock_clients(["a"])
    clients["a"].ping.return_value = False
    monitor = NodeHealthMonitor(clients, failure_threshold=1, recovery_threshold=2)
    monitor.check_once()
    assert monitor.is_dead("a")

    clients["a"].ping.return_value = True
    monitor.check_once()  # 1 consecutive ok

    clients["a"].ping.return_value = False
    monitor.check_once()  # a failure resets the ok streak to 0

    clients["a"].ping.return_value = True
    monitor.check_once()  # only 1 consecutive ok again, not 2
    assert monitor.is_dead("a"), "a failure in between should reset the recovery streak"


def test_dead_nodes_returns_current_set():
    clients = _mock_clients(["a", "b", "c"])
    clients["a"].ping.return_value = False
    clients["b"].ping.return_value = True
    clients["c"].ping.return_value = False
    monitor = NodeHealthMonitor(clients, failure_threshold=1)

    monitor.check_once()

    assert monitor.dead_nodes() == {"a", "c"}


def test_start_and_stop_background_thread():
    """Smoke test that the background thread runs check_once() at least
    once and stop() cleanly joins it. Uses a short interval and a
    generous wait so this isn't flaky under CI load."""
    clients = _mock_clients(["a"])
    clients["a"].ping.return_value = False
    monitor = NodeHealthMonitor(clients, interval=0.05, failure_threshold=1)

    monitor.start()
    try:
        for _ in range(50):  # up to ~2.5s
            if monitor.is_dead("a"):
                break
            import time
            time.sleep(0.05)
        assert monitor.is_dead("a"), "background thread never ran a check"
    finally:
        monitor.stop()
