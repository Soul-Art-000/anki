# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Accounts, login sessions and classes, stored apart from the users' collections."""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 200
ROLES = ("admin", "teacher", "student")
USERNAME_RE = re.compile(r"[\w.\-]{2,40}")

SCHEMA = """
create table if not exists users (
  id integer primary key autoincrement,
  username text not null,
  username_key text not null unique,
  full_name text not null default '',
  -- empty until a password has been handed out
  password_hash text not null,
  role text not null check (role in ('admin', 'teacher', 'student')),
  -- identifies people that were imported from another system
  external_id text unique,
  active integer not null default 1,
  must_change_password integer not null default 0,
  created_at integer not null
);
create table if not exists sessions (
  token_hash text primary key,
  user_id integer not null references users(id) on delete cascade,
  created_at integer not null,
  expires_at integer not null
);
create index if not exists ix_sessions_user on sessions(user_id);
create table if not exists classes (
  id integer primary key autoincrement,
  name text not null unique
);
create table if not exists class_members (
  class_id integer not null references classes(id) on delete cascade,
  user_id integer not null references users(id) on delete cascade,
  primary key (class_id, user_id)
);
create index if not exists ix_members_user on class_members(user_id);
create table if not exists packages (
  id integer primary key autoincrement,
  class_id integer not null references classes(id) on delete cascade,
  title text not null,
  file_name text not null,
  card_count integer not null,
  uploaded_by integer references users(id),
  created_at integer not null
);
create table if not exists package_notes (
  package_id integer not null references packages(id) on delete cascade,
  guid text not null,
  primary key (package_id, guid)
) without rowid;
create table if not exists deliveries (
  package_id integer not null references packages(id) on delete cascade,
  user_id integer not null references users(id) on delete cascade,
  delivered_at integer not null,
  error text not null default '',
  primary key (package_id, user_id)
);
"""


class AccountError(Exception):
    "An error that is safe to show to the user."


@dataclass(frozen=True)
class User:
    id: int
    username: str
    full_name: str
    role: str
    has_password: bool
    external_id: str | None
    active: bool
    must_change_password: bool
    created_at: int

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def is_staff(self) -> bool:
        return self.role in ("admin", "teacher")


@dataclass(frozen=True)
class SchoolClass:
    id: int
    name: str


@dataclass(frozen=True)
class Package:
    id: int
    class_id: int
    title: str
    file_name: str
    card_count: int
    created_at: int
    uploaded_by: str


def _username_key(username: str) -> str:
    # Turkish dotted/dotless I would otherwise allow look-alike accounts, as
    # "I".casefold() is "i" while "ı" is left alone.
    return username.strip().replace("İ", "i").replace("ı", "i").casefold()


TURKISH_ALPHABET = "abcçdefgğhıijklmnoöpqrsştuüvwxyz"


def _turkish_key(text: str) -> list[int]:
    text = text.replace("I", "ı").replace("İ", "i").lower()
    return [
        TURKISH_ALPHABET.index(c) if c in TURKISH_ALPHABET else ord(c) - 1000
        for c in text
    ]


def sort_people(users: list[User]) -> list[User]:
    return sorted(users, key=lambda user: _turkish_key(user.full_name))


def short_names(full_names: list[str]) -> list[str]:
    """Ayşe Gül Çınar -> Ayşe Gül Ç.

    Names that would look the same get as many more letters as they need."""
    split = [name.rsplit(None, 1) for name in full_names]

    def shorten(index: int, letters: int) -> str:
        if len(split[index]) < 2:
            return full_names[index]
        first, last = split[index]
        return (
            f"{first} {last}" if letters >= len(last) else f"{first} {last[:letters]}."
        )

    letters = [1] * len(full_names)
    longest = max(map(len, full_names), default=0)
    for _ in range(longest):
        names = [shorten(i, n) for i, n in enumerate(letters)]
        if len(set(names)) == len(names):
            break
        letters = [n + (names.count(names[i]) > 1) for i, n in enumerate(letters)]
    return [shorten(i, n) for i, n in enumerate(letters)]


def username_from_name(full_name: str) -> str:
    "Ayşe Gül Çınar -> ayse.cinar"
    text = full_name.translate(
        str.maketrans("çğıöşüÇĞIİÖŞÜâîûÂÎÛ", "cgiosucgiiosuaiuaiu")
    )
    words = re.findall(r"[a-z0-9]+", text.lower())
    if not words:
        raise AccountError(f"Bu addan kullanıcı adı üretilemedi: {full_name!r}")
    result = words[0] if len(words) == 1 else f"{words[0]}.{words[-1]}"
    return result[:36] if len(result) > 1 else f"{result}1"


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _check_password_rules(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AccountError(f"Parola en az {MIN_PASSWORD_LENGTH} karakter olmalı.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise AccountError("Parola çok uzun.")


class Accounts:
    def __init__(self, path: Path, session_days: int = 14) -> None:
        self._path = path
        self._session_secs = session_days * 86400
        self._dummy_hash = generate_password_hash(secrets.token_hex())
        with self._db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=10)
        try:
            db.row_factory = sqlite3.Row
            db.execute("pragma foreign_keys = on")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _user(row: sqlite3.Row) -> User:
        return User(
            id=row["id"],
            username=row["username"],
            full_name=row["full_name"] or row["username"],
            role=row["role"],
            has_password=bool(row["password_hash"]),
            external_id=row["external_id"],
            active=bool(row["active"]),
            must_change_password=bool(row["must_change_password"]),
            created_at=row["created_at"],
        )

    # Users
    ######################################################################

    def create_user(
        self,
        username: str,
        password: str | None,
        *,
        role: str = "student",
        full_name: str = "",
        external_id: str | None = None,
        must_change_password: bool = False,
    ) -> User:
        username = username.strip()
        if not USERNAME_RE.fullmatch(username):
            raise AccountError(
                "Kullanıcı adı 2-40 karakter olmalı; harf, rakam, nokta, tire ve "
                "alt çizgi içerebilir."
            )
        if role not in ROLES:
            raise AccountError("Geçersiz görev.")
        if password is not None:
            _check_password_rules(password)
        try:
            with self._db() as db:
                cur = db.execute(
                    "insert into users (username, username_key, full_name, password_hash,"
                    " role, external_id, must_change_password, created_at)"
                    " values (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        username,
                        _username_key(username),
                        full_name.strip()[:100],
                        generate_password_hash(password) if password else "",
                        role,
                        external_id,
                        must_change_password,
                        int(time.time()),
                    ),
                )
                user_id = cur.lastrowid
        except sqlite3.IntegrityError as exc:
            raise AccountError("Bu kullanıcı adı zaten var.") from exc
        assert user_id is not None
        user = self.get_user(user_id)
        assert user is not None
        return user

    def get_user(self, user_id: int) -> User | None:
        with self._db() as db:
            row = db.execute("select * from users where id = ?", (user_id,)).fetchone()
        return self._user(row) if row else None

    def list_users(self) -> list[User]:
        with self._db() as db:
            rows = db.execute("select * from users order by username_key").fetchall()
        return sort_people([self._user(row) for row in rows])

    def update_user(
        self, user_id: int, *, active: bool | None = None, role: str | None = None
    ) -> User:
        if role is not None and role not in ROLES:
            raise AccountError("Geçersiz görev.")
        with self._db() as db:
            # take the write lock first, so that two admins can't demote each other
            db.execute("begin immediate")
            row = db.execute("select * from users where id = ?", (user_id,)).fetchone()
            if not row:
                raise AccountError("Kullanıcı bulunamadı.")
            new_active = row["active"] if active is None else int(active)
            new_role = role or row["role"]
            db.execute(
                "update users set active = ?, role = ? where id = ?",
                (new_active, new_role, user_id),
            )
            admins = db.execute(
                "select count(*) from users where active and role = 'admin'"
            ).fetchone()[0]
            if not admins:
                raise AccountError("En az bir etkin yönetici kalmalı.")
            if not new_active:
                db.execute("delete from sessions where user_id = ?", (user_id,))
        user = self.get_user(user_id)
        assert user is not None
        return user

    def set_password(
        self, user_id: int, password: str, *, must_change_password: bool = False
    ) -> None:
        "Changes the password and signs the user out everywhere."
        _check_password_rules(password)
        with self._db() as db:
            cur = db.execute(
                "update users set password_hash = ?, must_change_password = ? where id = ?",
                (generate_password_hash(password), must_change_password, user_id),
            )
            if not cur.rowcount:
                raise AccountError("Kullanıcı bulunamadı.")
            db.execute("delete from sessions where user_id = ?", (user_id,))

    def check_login(self, username: str, password: str) -> User | None:
        with self._db() as db:
            row = db.execute(
                "select * from users where username_key = ?", (_username_key(username),)
            ).fetchone()
        # Always verify a hash, so that timing doesn't reveal which names exist.
        password_ok = check_password_hash(
            (row and row["password_hash"]) or self._dummy_hash,
            password[: MAX_PASSWORD_LENGTH + 1],
        )
        if row and password_ok and row["active"]:
            return self._user(row)
        return None

    def user_by_name(self, username: str) -> User | None:
        with self._db() as db:
            row = db.execute(
                "select * from users where username_key = ? and active",
                (_username_key(username),),
            ).fetchone()
        return self._user(row) if row else None

    def set_username(self, user_id: int, username: str) -> None:
        if not USERNAME_RE.fullmatch(username):
            raise AccountError("Geçersiz kullanıcı adı.")
        try:
            with self._db() as db:
                db.execute(
                    "update users set username = ?, username_key = ? where id = ?",
                    (username, _username_key(username), user_id),
                )
        except sqlite3.IntegrityError as exc:
            raise AccountError(f"Bu kullanıcı adı zaten var: {username}") from exc

    # Classes
    ######################################################################

    def create_class(self, name: str) -> SchoolClass:
        name = name.strip()
        if not name or len(name) > 60:
            raise AccountError("Sınıf adı boş veya çok uzun.")
        try:
            with self._db() as db:
                cur = db.execute("insert into classes (name) values (?)", (name,))
        except sqlite3.IntegrityError as exc:
            raise AccountError("Bu sınıf zaten var.") from exc
        assert cur.lastrowid is not None
        return SchoolClass(cur.lastrowid, name)

    def classes(self, user_id: int | None = None) -> list[SchoolClass]:
        "All classes, or those that the user is a member of."
        with self._db() as db:
            rows = db.execute(
                "select * from classes where ? is null or id in"
                " (select class_id from class_members where user_id = ?) order by name",
                (user_id, user_id),
            ).fetchall()
        return [SchoolClass(row["id"], row["name"]) for row in rows]

    def class_ids_by_user(self) -> dict[int, list[int]]:
        result: dict[int, list[int]] = {}
        with self._db() as db:
            for row in db.execute("select * from class_members order by class_id"):
                result.setdefault(row["user_id"], []).append(row["class_id"])
        return result

    def set_classes(self, user_id: int, class_ids: list[int]) -> None:
        try:
            with self._db() as db:
                db.execute("delete from class_members where user_id = ?", (user_id,))
                db.executemany(
                    "insert into class_members (class_id, user_id) values (?, ?)",
                    [(class_id, user_id) for class_id in set(class_ids)],
                )
        except sqlite3.IntegrityError as exc:
            raise AccountError("Sınıf bulunamadı.") from exc

    def students(self, class_id: int) -> list[User]:
        with self._db() as db:
            rows = db.execute(
                "select u.* from users u join class_members m on m.user_id = u.id"
                " where m.class_id = ? and u.role = 'student' and u.active",
                (class_id,),
            ).fetchall()
        return sort_people([self._user(row) for row in rows])

    def user_by_external_id(self, external_id: str) -> User | None:
        with self._db() as db:
            row = db.execute(
                "select * from users where external_id = ?", (external_id,)
            ).fetchone()
        return self._user(row) if row else None

    def external_ids(self, source: str) -> set[str]:
        with self._db() as db:
            rows = db.execute(
                "select external_id from users where active and external_id is not null"
            ).fetchall()
        return {r[0] for r in rows if r[0].startswith(f"{source}:")}

    def set_full_name(self, user_id: int, full_name: str) -> None:
        with self._db() as db:
            db.execute(
                "update users set full_name = ? where id = ?",
                (full_name.strip()[:100], user_id),
            )

    # Packages handed out to classes
    ######################################################################

    def add_package(  # noqa: PLR0913
        self,
        class_id: int,
        title: str,
        file_name: str,
        card_count: int,
        guids: list[str],
        uploaded_by: int | None,
    ) -> int:
        with self._db() as db:
            cur = db.execute(
                "insert into packages (class_id, title, file_name, card_count,"
                " uploaded_by, created_at) values (?, ?, ?, ?, ?, ?)",
                (class_id, title, file_name, card_count, uploaded_by, int(time.time())),
            )
            assert cur.lastrowid is not None
            db.executemany(
                "insert or ignore into package_notes values (?, ?)",
                [(cur.lastrowid, guid) for guid in guids],
            )
        return cur.lastrowid

    @staticmethod
    def _package(row: sqlite3.Row) -> Package:
        return Package(
            id=row["id"],
            class_id=row["class_id"],
            title=row["title"],
            file_name=row["file_name"],
            card_count=row["card_count"],
            created_at=row["created_at"],
            uploaded_by=row["uploader"] or "",
        )

    def packages(self, class_id: int) -> list[Package]:
        with self._db() as db:
            rows = db.execute(
                "select p.*, u.full_name as uploader from packages p"
                " left join users u on u.id = p.uploaded_by"
                " where class_id = ? order by p.id desc",
                (class_id,),
            ).fetchall()
        return [self._package(row) for row in rows]

    def package_guids(self, package_id: int) -> list[str]:
        with self._db() as db:
            rows = db.execute(
                "select guid from package_notes where package_id = ?", (package_id,)
            ).fetchall()
        return [row["guid"] for row in rows]

    def delete_package(self, package_id: int) -> bool:
        """Stops handing out a package.

        True if its file isn't used by another class any more."""
        with self._db() as db:
            row = db.execute(
                "delete from packages where id = ? returning file_name", (package_id,)
            ).fetchone()
            if not row:
                return False
            used = db.execute(
                "select 1 from packages where file_name = ?", (row["file_name"],)
            ).fetchone()
        return not used

    def undelivered(self, user_id: int) -> list[Package]:
        with self._db() as db:
            rows = db.execute(
                "select p.*, '' as uploader from packages p"
                " join class_members m on m.class_id = p.class_id"
                " join users u on u.id = m.user_id and u.role = 'student'"
                " left join deliveries d on d.package_id = p.id and d.user_id = u.id"
                " where u.id = ? and d.user_id is null order by p.id",
                (user_id,),
            ).fetchall()
        return [self._package(row) for row in rows]

    def record_delivery(self, package_id: int, user_id: int, error: str = "") -> None:
        # the package may have been deleted in the meantime
        with self._db() as db:
            db.execute(
                "insert or replace into deliveries select id, ?, ?, ? from packages"
                " where id = ?",
                (user_id, int(time.time()), error, package_id),
            )

    def delivery_counts(self, class_id: int) -> dict[int, tuple[int, int]]:
        "Per package, the number of successful and failed deliveries."
        with self._db() as db:
            rows = db.execute(
                "select package_id, sum(error = '') as ok, sum(error != '') as failed"
                " from deliveries where package_id in"
                " (select id from packages where class_id = ?) group by package_id",
                (class_id,),
            ).fetchall()
        return {row["package_id"]: (row["ok"], row["failed"]) for row in rows}

    # Sessions
    ######################################################################

    def create_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self._db() as db:
            db.execute("delete from sessions where expires_at < ?", (now,))
            db.execute(
                "insert into sessions values (?, ?, ?, ?)",
                (_token_hash(token), user_id, now, now + self._session_secs),
            )
        return token

    def user_for_session(self, token: str) -> User | None:
        with self._db() as db:
            row = db.execute(
                "select u.* from users u join sessions s on s.user_id = u.id"
                " where s.token_hash = ? and s.expires_at > ? and u.active",
                (_token_hash(token), int(time.time())),
            ).fetchone()
        return self._user(row) if row else None

    def delete_session(self, token: str) -> None:
        with self._db() as db:
            db.execute(
                "delete from sessions where token_hash = ?", (_token_hash(token),)
            )


class LoginLimiter:
    """Slows down password guessing.

    The per-address limit is looser, as a whole classroom may share one address.
    """

    WINDOW_SECS = 600
    MAX_PER_ACCOUNT = 8
    MAX_PER_ADDRESS = 60
    # From all addresses together, for passwords that also open another system.
    MAX_PER_EXTERNAL_ACCOUNT = 8

    def __init__(self) -> None:
        self._failures: defaultdict[tuple[str, ...], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _limits(self, username: str, address: str) -> list[tuple[tuple[str, ...], int]]:
        return [
            ((address, _username_key(username)), self.MAX_PER_ACCOUNT),
            ((address,), self.MAX_PER_ADDRESS),
        ]

    def is_blocked(
        self, username: str, address: str, *, external: bool = False
    ) -> bool:
        cutoff = time.monotonic() - self.WINDOW_SECS
        with self._lock:
            for key in list(self._failures):
                times = self._failures[key]
                while times and times[0] < cutoff:
                    times.popleft()
                if not times:
                    del self._failures[key]
            limits = self._limits(username, address)
            if external:
                key = ("", _username_key(username))
                limits.append((key, self.MAX_PER_EXTERNAL_ACCOUNT))
            return any(
                len(self._failures.get(key, ())) >= limit for key, limit in limits
            )

    def record_failure(self, username: str, address: str) -> None:
        with self._lock:
            for key, _limit in self._limits(username, address):
                self._failures[key].append(time.monotonic())
            self._failures[("", _username_key(username))].append(time.monotonic())

    def record_success(self, username: str, address: str) -> None:
        with self._lock:
            for place in (address, ""):
                self._failures.pop((place, _username_key(username)), None)
