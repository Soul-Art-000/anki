# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Keeps one Anki collection per user, and serialises access to each."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import anki.lang
import anki.latex
from anki.collection import Collection

logger = logging.getLogger(__name__)


def _refuse_latex(*_args: object) -> str:
    return "LaTeX görselleri bu sunucuda üretilmez; MathJax kullanın."


# [latex] tags run the system's LaTeX on text the user controls, which would let
# any user read files on the server. A collection setting guards this in Anki, but
# users (or decks) control that too, so the code path is removed.
anki.latex._save_latex_image = _refuse_latex  # type: ignore[assignment]


class _Entry:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.col: Collection | None = None
        self.last_used = 0.0


class CollectionPool:
    """Collections are opened on demand and closed when idle.

    Anki takes an exclusive lock on a collection, so only one server process may
    use a data folder at a time.
    """

    def __init__(self, base: Path, idle_close_secs: int = 600) -> None:
        self._base = base
        self._idle_close_secs = idle_close_secs
        self._entries: dict[int, _Entry] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        anki.lang.set_lang("tr")

    def user_dir(self, user_id: int) -> Path:
        return self._base / str(int(user_id))

    def media_dir(self, user_id: int) -> Path:
        return self.user_dir(user_id) / "collection.media"

    def _entry(self, user_id: int) -> _Entry:
        with self._lock:
            return self._entries.setdefault(user_id, _Entry())

    @contextmanager
    def use(self, user_id: int) -> Iterator[Collection]:
        entry = self._entry(user_id)
        with entry.lock:
            if entry.col is None:
                folder = self.user_dir(user_id)
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
                entry.col = Collection(str(folder / "collection.anki2"))
            try:
                yield entry.col
            finally:
                entry.last_used = time.monotonic()

    def peek(self, user_id: int) -> Collection | None:
        """The collection if open, without waiting for the operation in progress.

        Only for calls that are safe to make concurrently: progress and abort.
        """
        return self._entry(user_id).col

    def close(self, user_id: int) -> None:
        entry = self._entry(user_id)
        with entry.lock:
            self._close_entry(user_id, entry)

    def _close_entry(self, user_id: int, entry: _Entry) -> None:
        if entry.col is None:
            return
        backups = self.user_dir(user_id) / "backups"
        try:
            backups.mkdir(exist_ok=True)
            entry.col.create_backup(
                backup_folder=str(backups), force=False, wait_for_completion=True
            )
        except Exception:
            logger.exception("backup failed for user %s", user_id)
        entry.col.close()
        entry.col = None

    def close_idle(self) -> None:
        cutoff = time.monotonic() - self._idle_close_secs
        with self._lock:
            entries = list(self._entries.items())
        for user_id, entry in entries:
            if entry.col is None or entry.last_used > cutoff:
                continue
            # busy means not idle
            if entry.lock.acquire(blocking=False):
                try:
                    if entry.last_used <= cutoff:
                        self._close_entry(user_id, entry)
                except Exception:
                    logger.exception("closing collection of user %s", user_id)
                finally:
                    entry.lock.release()

    def start_idle_closer(self) -> None:
        def run() -> None:
            while not self._stop.wait(60):
                self.close_idle()

        threading.Thread(target=run, daemon=True, name="idle-closer").start()

    def shutdown(self) -> None:
        self._stop.set()
        with self._lock:
            user_ids = list(self._entries)
        for user_id in user_ids:
            self.close(user_id)
