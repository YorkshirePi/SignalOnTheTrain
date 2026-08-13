"""Mobile-link quality probing and scoring.

The PC is tethered to the phone's mobile hotspot, so all of the PC's traffic
rides the same cellular connection whose reception we care about. We can't read
the phone's radio directly, but when reception drops, TCP connections through
the tether slow down and start failing - a faithful proxy for bars on the
phone. Each probe opens a bare TCP connection to a well-known host (no payload,
so it costs almost no mobile data) and times the handshake; failures and high
latency both pull the quality score down.

A background sampler thread takes one probe every `interval` seconds and keeps a
rolling buffer of recent samples. Scoring turns a window of samples into a 0-100
quality score and a red/amber/green (RAG) band.
"""
from __future__ import annotations

import socket
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass


@dataclass
class Sample:
    t: float  # epoch seconds
    ok: bool  # did any target connect within the timeout?
    latency_ms: float | None  # handshake time of the first target that connected


@dataclass
class Thresholds:
    green_min: float = 70.0
    amber_min: float = 35.0
    lat_good_ms: float = 80.0  # at/under this, latency scores 100
    lat_bad_ms: float = 600.0  # at/over this, latency scores 0
    red_loss: float = 0.6  # window loss fraction at/above this is forced RED

    @classmethod
    def from_dict(cls, d: dict | None) -> "Thresholds":
        if not d:
            return cls()
        f = cls()
        return cls(
            green_min=float(d.get("green_min", f.green_min)),
            amber_min=float(d.get("amber_min", f.amber_min)),
            lat_good_ms=float(d.get("lat_good_ms", f.lat_good_ms)),
            lat_bad_ms=float(d.get("lat_bad_ms", f.lat_bad_ms)),
            red_loss=float(d.get("red_loss", f.red_loss)),
        )


# Anycast resolvers that answer TCP/443 almost everywhere; the first to connect
# wins. Ordered so a single blocked host doesn't spoil an otherwise good sample.
DEFAULT_TARGETS: list[tuple[str, int]] = [
    ("1.1.1.1", 443),
    ("8.8.8.8", 443),
    ("9.9.9.9", 443),
]
DEFAULT_INTERVAL_S = 2.0
DEFAULT_TIMEOUT_S = 2.0


def probe_once(targets: list[tuple[str, int]], timeout_s: float) -> Sample:
    """One probe: connect to targets in order, stop at the first success."""
    for host, port in targets:
        start = time.perf_counter()
        try:
            conn = socket.create_connection((host, port), timeout=timeout_s)
            conn.close()
            return Sample(time.time(), True, (time.perf_counter() - start) * 1000.0)
        except OSError:
            continue
    return Sample(time.time(), False, None)


def window_score(samples: list[Sample], th: Thresholds) -> float | None:
    """Blend loss and latency over a window of samples into a 0-100 score.

    Returns None when there are no samples to judge (unknown, not red).
    """
    if not samples:
        return None
    successes = [s for s in samples if s.ok]
    loss = 1.0 - (len(successes) / len(samples))
    if loss >= th.red_loss:
        return 0.0
    lats = [s.latency_ms for s in successes if s.latency_ms is not None]
    if not lats:
        return 0.0
    lat = statistics.median(lats)
    if lat <= th.lat_good_ms:
        latency_score = 100.0
    elif lat >= th.lat_bad_ms:
        latency_score = 0.0
    else:
        span = th.lat_bad_ms - th.lat_good_ms
        latency_score = 100.0 * (th.lat_bad_ms - lat) / span
    # Occasional loss should still drag a good-latency window down.
    return round((1.0 - loss) * latency_score, 1)


def classify(score: float | None, th: Thresholds) -> str:
    if score is None:
        return "unknown"
    if score >= th.green_min:
        return "green"
    if score >= th.amber_min:
        return "amber"
    return "red"


class Sampler:
    """Background thread that probes the link and keeps recent samples."""

    def __init__(
        self,
        targets: list[tuple[str, int]] | None = None,
        interval_s: float = DEFAULT_INTERVAL_S,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_age_s: float = 6 * 3600,
    ) -> None:
        self.targets = targets or list(DEFAULT_TARGETS)
        self.interval_s = interval_s
        self.timeout_s = timeout_s
        self.max_age_s = max_age_s
        self._samples: deque[Sample] = deque()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="signal-sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def configure(self, targets: list[tuple[str, int]], interval_s: float, timeout_s: float) -> None:
        self.targets = targets
        self.interval_s = interval_s
        self.timeout_s = timeout_s

    def _run(self) -> None:
        while not self._stop.is_set():
            sample = probe_once(self.targets, self.timeout_s)
            with self._lock:
                self._samples.append(sample)
                self._prune()
            self._stop.wait(self.interval_s)

    def _prune(self) -> None:
        cutoff = time.time() - self.max_age_s
        while self._samples and self._samples[0].t < cutoff:
            self._samples.popleft()

    def samples_between(self, t0: float, t1: float) -> list[Sample]:
        with self._lock:
            return [s for s in self._samples if t0 <= s.t <= t1]

    def recent(self, window_s: float) -> list[Sample]:
        cutoff = time.time() - window_s
        with self._lock:
            return [s for s in self._samples if s.t >= cutoff]

    def latest(self) -> Sample | None:
        with self._lock:
            return self._samples[-1] if self._samples else None
