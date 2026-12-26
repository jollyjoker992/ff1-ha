"""Ask several sources at once, and stop waiting at a deadline: a source that hangs costs its own answer only.

The threads are daemons, so one still stuck in a slow connection never holds up the answer or the exit.
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Any, Callable, Hashable

TIMEOUT = 10.0          # seconds one stage (a search, or fetching the works) may take, and one request too
SETTLE = 2.0            # seconds the rest still get once an answer is good enough


class NotWaitedFor(Exception):
    """This task had not answered when the waiting stopped."""


def gather(tasks: dict[Hashable, Callable[[], Any]], timeout: float = TIMEOUT,
           enough: Callable[[Any], bool] | None = None, settle: float = SETTLE) -> dict[Hashable, Any]:
    """Run every task at once. Each key maps to the task's result or to the exception it ended with.

    `enough(result)` true for one result shortens the wait for the others to `settle` seconds.
    """
    done: queue.SimpleQueue = queue.SimpleQueue()

    def work(key: Hashable, task: Callable[[], Any]) -> None:
        try:
            done.put((key, task(), None))
        except Exception as e:  # noqa: BLE001  (handed to the caller, who knows which are expected)
            done.put((key, None, e))

    start = time.monotonic()
    deadline = start + timeout
    for key, task in tasks.items():
        threading.Thread(target=work, args=(key, task), daemon=True).start()
    out: dict[Hashable, Any] = {}
    while len(out) < len(tasks):
        try:
            key, result, error = done.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            break
        out[key] = result if error is None else error
        if error is None and enough is not None and enough(result):
            deadline = min(deadline, time.monotonic() + settle)
    waited = time.monotonic() - start
    # in the order asked, not the order answered: the same answers always rank the same
    return {key: out.get(key, NotWaitedFor(f"no answer in {waited:.0f} s")) for key in tasks}
