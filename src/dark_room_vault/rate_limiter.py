"""Thread-safe shared token-bucket bandwidth limiter and throughput tracker."""

from __future__ import annotations

import threading
import time
from collections import deque


class BandwidthLimiter:
    """Limits aggregate download throughput across worker threads in Mbps."""

    def __init__(self, max_mbps: float = 0.0) -> None:
        self._lock = threading.Lock()
        self._max_mbps = max(0.0, float(max_mbps))
        self._last_refill = time.monotonic()
        self._tokens = self._initial_burst(self._max_mbps)
        self._samples: deque[tuple[float, int]] = deque()

    @staticmethod
    def _initial_burst(max_mbps: float) -> float:
        if max_mbps <= 0.0:
            return 0.0
        rate = max_mbps * 125_000.0
        return max(32768.0, rate * 0.25)

    def get_limit_mbps(self) -> float:
        """Return current cap in Mbps (`0.0` means unlimited)."""
        with self._lock:
            return self._max_mbps

    def set_limit_mbps(self, max_mbps: float) -> None:
        """Update the cap in Mbps (`<= 0` disables throttling) while running."""
        with self._lock:
            self._max_mbps = max(0.0, float(max_mbps))
            self._last_refill = time.monotonic()
            self._tokens = self._initial_burst(self._max_mbps)

    def recommended_chunk_size(self) -> int:
        """Use smaller stream chunks when throttled for smoother pacing."""
        with self._lock:
            if self._max_mbps <= 0.0:
                return 131072
            if self._max_mbps <= 10.0:
                return 16384
            return 32768

    def consume(
        self,
        num_bytes: int,
        *,
        cancel_event: threading.Event | None = None,
        pause_event: threading.Event | None = None,
    ) -> None:
        """Block until `num_bytes` are permitted by the token bucket."""
        if num_bytes <= 0:
            return

        while True:
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Download cancelled.")
            if pause_event and pause_event.is_set():
                time.sleep(0.1)
                continue

            wait_seconds = 0.0
            now = time.monotonic()
            with self._lock:
                if self._max_mbps <= 0.0:
                    self._record_sample_locked(now, num_bytes)
                    return

                rate = self._max_mbps * 125_000.0
                burst = max(32768.0, rate * 0.25)
                elapsed = max(0.0, now - self._last_refill)
                self._tokens = min(burst, self._tokens + elapsed * rate)
                self._last_refill = now

                if self._tokens >= num_bytes:
                    self._tokens -= num_bytes
                    self._record_sample_locked(now, num_bytes)
                    return

                deficit = num_bytes - self._tokens
                wait_seconds = min(0.1, max(0.005, deficit / rate))

            time.sleep(wait_seconds)

    def current_mbps(self, window_seconds: float = 2.0) -> float:
        """Return recent observed aggregate download rate in Mbps."""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            while self._samples and self._samples[0][0] < cutoff:
                self._samples.popleft()
            if not self._samples:
                return 0.0
            total_bytes = sum(sz for _, sz in self._samples)
            span = max(0.25, now - self._samples[0][0])
            return (total_bytes * 8.0) / (span * 1_000_000.0)

    def _record_sample_locked(self, now: float, num_bytes: int) -> None:
        self._samples.append((now, num_bytes))
        cutoff = now - 2.5
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()
