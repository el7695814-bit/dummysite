"""Detect a real internet connection, with three explicit states.

- UNKNOWN: no result yet (the first check is still running). Starting is not allowed.
- ONLINE:  a public address answered. Starting is refused unless the bypass option is ticked.
- OFFLINE: no public address answered.
"""

from __future__ import annotations

import enum
import socket
from typing import Callable, Sequence

PROBE_TARGETS: Sequence[tuple[str, int]] = (("1.1.1.1", 443), ("8.8.8.8", 443))


class NetState(enum.Enum):
    UNKNOWN = "unknown"
    ONLINE = "online"
    OFFLINE = "offline"


def tcp_probe(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def internet_reachable(
    probe: Callable[[str, int], bool] = tcp_probe,
    targets: Sequence[tuple[str, int]] = PROBE_TARGETS,
) -> bool:
    """True if any target answers. One success is enough to count as online."""
    return any(probe(host, port) for host, port in targets)
