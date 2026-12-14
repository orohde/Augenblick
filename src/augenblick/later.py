"""Hand-overs that take long – a film of many gigabytes going to another disk – wait in a line and
run one after the other in the background. The page asks how far they are; nothing is kept on disk:
what was not finished when the program stops lies where it lay, and is asked for again."""

from __future__ import annotations

import logging
import secrets
import threading
import time

log = logging.getLogger("augenblick.later")

KEEP_DONE = 60.0            # seconds a finished one stays to be seen
KEEP_FAILED = 86400.0       # one that failed stays until somebody has seen it, a day at most


class Later:
    def __init__(self) -> None:
        self._items: list[dict] = []
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self.on_done = None                 # told when a round of work is done (open pages reload)

    def add(self, key: str, name: str, size: int, user: str, target: str, work) -> dict:
        """Put one in line – `work(tell)` does it, and says `tell(done, total)` on its way. A file
        that waits or runs already is not taken twice."""
        with self._lock:
            for item in self._items:
                if item["key"] == key and item["state"] in ("waiting", "running"):
                    return self._public(item)
            item = {"id": secrets.token_hex(6), "key": key, "name": name, "size": size, "user": user,
                    "target": target, "state": "waiting", "done": 0, "total": 0, "error": "",
                    "added": time.time(), "ended": 0.0, "work": work}
            self._items.append(item)
        self._wake.set()
        return self._public(item)

    @staticmethod
    def _public(item: dict) -> dict:
        return {k: v for k, v in item.items() if k not in ("work", "user")}

    def _tidy(self) -> None:
        now = time.time()
        self._items = [i for i in self._items if not (
            (i["state"] == "done" and now - i["ended"] > KEEP_DONE)
            or (i["state"] == "failed" and now - i["ended"] > KEEP_FAILED))]

    def mine(self, user: str) -> list[dict]:
        with self._lock:
            self._tidy()
            return [self._public(i) for i in self._items if i["user"] == user]

    def waiting(self, key: str) -> bool:
        with self._lock:
            return any(i["key"] == key and i["state"] in ("waiting", "running") for i in self._items)

    def seen(self, user: str, ident: str) -> bool:
        """Somebody has read what became of it: a finished or failed one leaves the list."""
        with self._lock:
            before = len(self._items)
            self._items = [i for i in self._items if not (
                i["id"] == ident and i["user"] == user and i["state"] in ("done", "failed"))]
            return len(self._items) < before

    def busy(self) -> bool:
        with self._lock:
            return any(i["state"] in ("waiting", "running") for i in self._items)

    def step(self) -> bool:
        """Do the next one that waits. False if none does."""
        with self._lock:
            item = next((i for i in self._items if i["state"] == "waiting"), None)
            if not item:
                return False
            item["state"] = "running"

        def tell(done: int, total: int) -> None:
            item["done"], item["total"] = done, total

        try:
            item["work"](tell)
            item["state"] = "done"
        except Exception as exc:
            log.warning("handing %s over failed: %s", item["name"], exc)
            item["error"] = (getattr(exc, "detail", None) or str(exc) or type(exc).__name__)[:200]
            item["state"] = "failed"
        item["ended"] = time.time()
        item["work"] = None
        return True

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self._wake.wait(60)
            self._wake.clear()
            worked = False
            while not stop.is_set() and self.step():
                worked = True
            if worked and self.on_done:
                self.on_done()
