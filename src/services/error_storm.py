"""Collapse repeated failures into ONE incident instead of one line per occurrence.

Owner rule (2026-12-03): a network blip is noise, but a *lasting* outage must still be
visible. So: count hits in a rolling window; open a single incident once the threshold
is crossed; keep counting silently while it stays open; write one `resolved` line when
the failures stop for long enough.
"""

import time
from collections import deque

WINDOW_SECONDS = 300.0  # count failures inside this window
THRESHOLD = 5  # this many inside the window opens an incident
DEDUPE_SECONDS = 900.0  # at most one incident per this period
QUIET_SECONDS = 120.0  # no failure for this long => recovered


class ErrorStorm:
    """Track one class of failure and decide when it deserves an incident.

    ``open_on_first`` is for logic errors: a single one is already worth reporting,
    and only the repeats get folded into it. Transient network errors keep it False so
    an isolated blip never produces a line.
    """

    def __init__(
        self,
        stage: str,
        *,
        window: float = WINDOW_SECONDS,
        threshold: int = THRESHOLD,
        dedupe: float = DEDUPE_SECONDS,
        quiet: float = QUIET_SECONDS,
        open_on_first: bool = False,
        clock=time.monotonic,
    ) -> None:
        self.stage = stage
        self.window = window
        self.threshold = threshold
        self.dedupe = dedupe
        self.quiet = quiet
        self.open_on_first = open_on_first
        self._clock = clock
        self._events: deque[float] = deque()
        self._opened_at: float | None = None
        self._count = 0
        self._detail = ""
        self._last_incident_at: float | None = None

    # -- helpers -----------------------------------------------------------
    def _recent(self, now: float) -> int:
        while self._events and now - self._events[0] > self.window:
            self._events.popleft()
        return len(self._events)

    def _detail_text(self, kind: str) -> str:
        return kind[:300]

    # -- public ------------------------------------------------------------
    @property
    def open(self) -> bool:
        return self._opened_at is not None

    @property
    def count(self) -> int:
        return self._count

    def note(self, kind: str) -> dict | None:
        """Record one failure. Returns an incident entry to append, or None."""
        now = self._clock()
        self._events.append(now)
        self._count += 1
        self._detail = self._detail_text(kind)

        if self._opened_at is not None:
            return None  # already reported: only the counter grows

        if self._last_incident_at is not None and now - self._last_incident_at < self.dedupe:
            return None  # inside the quiet period after a previous incident

        recent = self._recent(now)
        if not self.open_on_first and recent < self.threshold:
            return None

        self._opened_at = now
        self._last_incident_at = now
        entry = {
            "ts": None,  # filled on write
            "stage": self.stage,
            "title": (
                f"{self._count} lỗi {self._detail} trong {int(self.window // 60)} phút"
                if not self.open_on_first
                else f"Exception lặp lại: {self._detail}"
            ),
            "repeats": self._count,
            "window_seconds": int(self.window),
            "resolved": False,
        }
        return entry

    def poll(self) -> dict | None:
        """Return a `resolved` entry once the failure has been quiet long enough."""
        if self._opened_at is None:
            return None
        now = self._clock()
        last = self._events[-1] if self._events else self._opened_at
        if now - last < self.quiet:
            return None

        duration = int(now - self._opened_at)
        entry = {
            "stage": "resolved",
            "title": (
                f"{self.stage} kết thúc sau {duration}s, tổng {self._count} lỗi"
                f" ({self._detail})"
            ),
            "resolves_stage": self.stage,
            "duration_seconds": duration,
            "total_errors": self._count,
            "resolved": True,
        }
        self._opened_at = None
        self._count = 0
        self._detail = ""
        self._events.clear()
        return entry


# One tracker per failure family. Transients only speak up as a storm; logic errors
# are reported the first time and folded afterwards.
TRANSIENT_STORM = ErrorStorm("network_degraded", open_on_first=False)
LOGIC_STORM = ErrorStorm("unhandled_update", open_on_first=True)
