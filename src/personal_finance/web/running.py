"""One request to the AI advisor at a time for each person."""

from __future__ import annotations

import threading

from ..store import data_dir


class PersonalLock:
    def __init__(self) -> None:
        self._locks: dict = {}

    def acquire(self, blocking: bool = True) -> bool:
        return self._locks.setdefault(data_dir(), threading.Lock()).acquire(blocking=blocking)

    def release(self) -> None:
        self._locks[data_dir()].release()
