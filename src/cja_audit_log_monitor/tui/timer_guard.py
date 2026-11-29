"""Work around a Textual bug that can freeze the whole app when a toast is shown.

Textual removes each toast with a timer. The timer's interval is the time the toast's
notification has left, read when the toast is made. Textual checks that the notification
has not expired and makes the toast a moment later. If the notification expires in that
moment, the interval is below zero. Textual's timer cannot handle an interval of zero or
below. With one below zero it loops for ever without giving the event loop a turn, so the
app stops responding and cannot be quit. Textual 7.3 to 8.2 have this bug. It is rare,
and it is more likely on a busy machine.

``guard_timer_intervals`` makes every Textual timer use at least ``MIN_TIMER_SECONDS``.
"""

from __future__ import annotations

import functools
from typing import Any

from textual.timer import Timer

# An interval of zero or below is raised to this. A toast whose notification has already
# expired is then removed after this long.
MIN_TIMER_SECONDS = 0.01


def guard_timer_intervals() -> None:
    """Make Textual's Timer never start with an interval of zero or below."""
    if getattr(Timer, "_cja_interval_guard", False):
        return
    original_init = Timer.__init__

    @functools.wraps(original_init)
    def init(self: Timer, event_target: Any, interval: float, *args: Any, **kwargs: Any) -> None:
        original_init(self, event_target, max(interval, MIN_TIMER_SECONDS), *args, **kwargs)

    Timer.__init__ = init  # type: ignore[method-assign]
    Timer._cja_interval_guard = True  # type: ignore[attr-defined]
