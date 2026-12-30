"""The per-address rate limit: SmolAssist's, with the clock passed in."""

from __future__ import annotations

import ipaddress
from threading import Lock

# Addresses remembered at once, about 2 MB of them. A home server sees a few.
MAX_ADDRESSES = 10000


class RateLimiter:
    """Token bucket per address: burst at once, refilled at per_hour. 0 per hour: no limit.

    The buckets live in this process, so the service runs as ONE Gunicorn
    worker: with two, an address would have two allowances.

    They are kept in the order last used, so the work and the memory a request
    can cost are bounded, whoever asks: the ones to forget are at the front.
    """

    def __init__(self, per_hour: int, burst: int, max_addresses: int = MAX_ADDRESSES):
        self.rate = per_hour / 3600.0
        self.burst = burst
        self.max_addresses = max_addresses
        self.buckets: dict[str, tuple[float, float]] = {}
        self.lock = Lock()

    @staticmethod
    def key(address: str) -> str:
        """One bucket per IPv4 address, and per IPv6 /64: a host picks freely within its /64."""
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return address
        if ip.version == 6:
            if ip.ipv4_mapped is not None:
                return str(ip.ipv4_mapped)
            return str(ipaddress.ip_network(f"{ip}/64", strict=False))
        return str(ip)

    def take(self, address: str, now: float) -> float:
        """0 if allowed, else seconds until the next request would be. now: a monotonic clock."""
        if self.rate == 0:
            return 0.0
        key = self.key(address)
        with self.lock:
            # Out and in again: to the end of the order.
            tokens, last = self.buckets.pop(key, (float(self.burst), now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            allowed = tokens >= 1
            self.buckets[key] = (tokens - 1 if allowed else tokens, now)
            self._forget(now)
            return 0.0 if allowed else (1 - tokens) / self.rate

    def _forget(self, now: float) -> None:
        """Drop the addresses idle longest: two at most, as a request adds one at most.

        One whose bucket has filled again is as good as new, and nothing is
        lost. Past max_addresses one goes earlier, and that address has a fresh
        burst: better than turning every new address away, and whoever has
        10,000 to ask from gains nothing by it.
        """
        full = self.burst / self.rate
        for _ in range(2):
            key, (_, last) = next(iter(self.buckets.items()))
            if now - last <= full and len(self.buckets) <= self.max_addresses:
                return
            del self.buckets[key]
