# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Handing out decks to classes, and what teachers can see of the studying."""

from __future__ import annotations

import logging
import os
import secrets
import shutil
import tempfile
import threading
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from anki.collection import (
    Collection,
    ImportAnkiPackageOptions,
    ImportAnkiPackageRequest,
)
from anki.errors import AnkiException
from anki.utils import strip_html_media

from .accounts import AccountError, Accounts, Package, User
from .collections import CollectionPool

logger = logging.getLogger(__name__)

HISTORY_DAYS = 14
# answers that took longer than this are assumed to be a break
MAX_ANSWER_MS = 60_000
# reviews made by studying: learning, review, relearning and filtered decks
STUDY_FILTER = "ease between 1 and 4 and type between 0 and 3"


def _import(col: Collection, path: str) -> None:
    col.import_anki_package(
        ImportAnkiPackageRequest(
            package_path=path,
            options=ImportAnkiPackageOptions(
                with_scheduling=False, with_deck_configs=False
            ),
        )
    )


class Classroom:
    def __init__(self, accounts: Accounts, pool: CollectionPool, base: Path) -> None:
        self._accounts = accounts
        self._pool = pool
        self._base = base

    # Handing out decks
    ######################################################################

    def add_package(
        self, path: str, title: str, class_ids: Iterable[int], uploaded_by: int | None
    ) -> int:
        """Checks an .apkg file, and hands it out to the classes.

        Returns the number of cards in it."""
        with tempfile.TemporaryDirectory(dir=self._base.parent) as folder:
            col = Collection(os.path.join(folder, "collection.anki2"))
            try:
                _import(col, path)
                assert col.db is not None
                guids = col.db.list("select guid from notes")
                card_count = col.card_count()
                names = {
                    col.decks.name(did).split("::")[0]
                    for did in col.db.list("select distinct did from cards")
                }
            finally:
                col.close()
        if not card_count:
            raise AccountError("Dosyada kart yok.")
        title = title.strip()[:100] or ", ".join(sorted(names))[:100]

        self._base.mkdir(exist_ok=True, mode=0o700)
        file_name = f"{secrets.token_hex(12)}.apkg"
        shutil.copyfile(path, self._base / file_name)
        class_ids = set(class_ids)
        for class_id in class_ids:
            self._accounts.add_package(
                class_id, title, file_name, card_count, guids, uploaded_by
            )
        students = {s.id for c in class_ids for s in self._accounts.students(c)}
        threading.Thread(
            target=self._deliver_all, args=(sorted(students),), daemon=True
        ).start()
        return card_count

    def _deliver_all(self, user_ids: list[int]) -> None:
        for user_id in user_ids:
            try:
                self.deliver(user_id)
            except Exception:
                # will be tried again when the student opens the app
                logger.exception("delivering to user %s", user_id)

    def deliver(self, user_id: int) -> None:
        "Adds the decks of the student's classes that they don't have yet."
        if not self._accounts.undelivered(user_id):
            return
        with self._pool.use(user_id) as col:
            # look again, as another request may have delivered them while we waited
            for package in self._accounts.undelivered(user_id):
                error = ""
                try:
                    _import(col, str(self._base / package.file_name))
                except AnkiException as exc:
                    logger.exception("package %s for user %s", package.id, user_id)
                    error = str(exc) or "bilinmeyen hata"
                self._accounts.record_delivery(package.id, user_id, error)
        # reopening clears the undo history, so that a student can't undo the import
        self._pool.close(user_id)

    def delete_package(self, package: Package) -> None:
        if self._accounts.delete_package(package.id):
            (self._base / package.file_name).unlink(missing_ok=True)

    # Analysis
    ######################################################################

    def _note_ids(self, col: Collection, guids: list[str]) -> set[int]:
        assert col.db is not None
        wanted = set(guids)
        return {
            nid
            for nid, guid in col.db.all("select id, guid from notes")
            if guid in wanted
        }

    def student_summary(
        self, student: User, packages: dict[int, list[str]], days: int | None
    ) -> StudentSummary:
        """What the student did in the last `days` days, today included.

        Counts cover all studying. The text of cards is only ever taken from the
        class's own decks, as the student's other cards are private."""
        summary = StudentSummary(student)
        if not (self._pool.user_dir(student.id) / "collection.anki2").exists():
            return summary
        with self._pool.use(student.id) as col:
            assert col.db is not None
            day_end = col.sched.day_cutoff
            start_ms = 0 if days is None else (day_end - days * 86400) * 1000
            rows = col.db.all(
                "select id, ease, min(time, ?), type,"
                " (select nid from cards where cards.id = revlog.cid)"
                f" from revlog where {STUDY_FILTER} and id >= ?",
                MAX_ANSWER_MS,
                min(start_ms, (day_end - HISTORY_DAYS * 86400) * 1000),
            )
            summary.last_studied = (
                col.db.scalar(f"select max(id) from revlog where {STUDY_FILTER}") or 0
            ) // 1000
            texts: dict[int, str] = {}
            class_notes: set[int] = set()
            for package_id, guids in packages.items():
                note_ids = self._note_ids(col, guids)
                class_notes |= note_ids
                cards = col.db.all("select nid, reps, ivl from cards")
                mine = [(reps, ivl) for nid, reps, ivl in cards if nid in note_ids]
                summary.packages[package_id] = {
                    "total": len(mine),
                    "seen": sum(reps > 0 for reps, _ in mine),
                    # Anki's own definition of a mature card
                    "mature": sum(ivl >= 21 for _, ivl in mine),
                }
            active_days = set()
            for id_ms, ease, millis, kind, nid in rows:
                days_ago = int((day_end - 1 - id_ms // 1000) // 86400)
                if 0 <= days_ago < HISTORY_DAYS:
                    summary.history[HISTORY_DAYS - 1 - days_ago] += 1
                if id_ms < start_ms:
                    continue
                active_days.add(days_ago)
                summary.reviews += 1
                summary.millis += millis
                # first steps of a new card aren't a test of memory
                if kind != 0:
                    summary.recalls += 1
                    summary.recalled += ease > 1
                if nid in class_notes:
                    if nid not in texts:
                        note = col.get_note(nid)
                        texts[nid] = note.guid
                        summary.note_texts[note.guid] = strip_html_media(
                            note.fields[0]
                        )[:120]
                    summary.answers[texts[nid]] += 1
                    summary.lapses[texts[nid]] += ease == 1
            summary.active_days = len(active_days)
        return summary


class StudentSummary:
    def __init__(self, student: User) -> None:
        self.student = student
        self.reviews = 0
        self.millis = 0
        self.recalls = 0
        self.recalled = 0
        self.active_days = 0
        self.last_studied = 0
        self.history = [0] * HISTORY_DAYS
        self.packages: dict[int, dict[str, int]] = {}
        # by note GUID, which is the same for all students
        self.answers: Counter[str] = Counter()
        self.lapses: Counter[str] = Counter()
        self.note_texts: dict[str, str] = {}

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.student.id,
            "name": self.student.full_name,
            "username": self.student.username,
            "has_password": self.student.has_password,
            "reviews": self.reviews,
            "minutes": round(self.millis / 60000),
            "active_days": self.active_days,
            "recall": round(100 * self.recalled / self.recalls)
            if self.recalls
            else None,
            "last_studied": self.last_studied,
            "history": self.history,
            "packages": {str(key): value for key, value in self.packages.items()},
        }


@dataclass
class HardNote:
    text: str
    answers: int
    lapses: int
    students: int


def hardest_notes(summaries: list[StudentSummary], limit: int = 10) -> list[HardNote]:
    "The class's notes that were most often forgotten."
    notes: dict[str, HardNote] = {}
    for summary in summaries:
        for guid, answers in summary.answers.items():
            note = notes.setdefault(guid, HardNote(summary.note_texts[guid], 0, 0, 0))
            note.answers += answers
            note.lapses += summary.lapses[guid]
            note.students += summary.lapses[guid] > 0
    hard = [note for note in notes.values() if note.lapses]
    hard.sort(key=lambda n: (-n.lapses / n.answers * min(n.answers, 5), -n.lapses))
    return hard[:limit]
