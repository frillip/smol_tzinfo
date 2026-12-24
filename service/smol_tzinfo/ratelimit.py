"""The per-address rate limit: smol_assist's, with the clock passed in."""

from __future__ import annotations

import ipaddress
from threading import Lock


class RateLimiter:
    """Token bucket per address: burst at once, refilled at per_hour. 0 per hour: no limit.

    The buckets live in this process, so the service runs as ONE Gunicorn
    worker: with two, an address would have two allowances.
    """

    def __init__(self, per_hour: int, burst: int):
        self.rate = per_hour / 3600.0
        self.burst = burst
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
            tokens, last = self.buckets.get(key, (float(self.burst), now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens >= 1:
                self.buckets[key] = (tokens - 1, now)
                if len(self.buckets) > 10000:
                    self._sweep(now)
                return 0.0
            self.buckets[key] = (tokens, now)
            return (1 - tokens) / self.rate

    def _sweep(self, now: float) -> None:
        full = self.burst / self.rate
        for k in [k for k, (_, last) in self.buckets.items() if now - last > full]:
            del self.buckets[k]
