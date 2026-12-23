# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""The HTTP layer: login, admin and study endpoints, and Anki's own web pages."""

from __future__ import annotations

import logging
import mimetypes
import os
import re
import secrets
import tempfile
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import flask
from flask import Flask, Response, abort, g, jsonify, request
from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.exceptions import HTTPException
from werkzeug.security import safe_join

from anki import generic_pb2
from anki.cards import Card, CardId
from anki.collection import (
    Collection,
    DeckIdLimit,
    ExportAnkiPackageOptions,
    ImportAnkiPackageOptions,
    ImportAnkiPackageRequest,
    ImportCsvRequest,
    Progress,
)
from anki.decks import DeckId, DeckTreeNode
from anki.errors import AnkiException, NotFoundError
from anki.models import NotetypeId
from anki.notes import Note, NoteId
from anki.scheduler.v3 import CardAnswer, QueuedCards
from anki.scheduler.v3 import Scheduler as V3Scheduler
from anki.utils import strip_html_media, to_json_bytes

from .accounts import (
    AccountError,
    Accounts,
    LoginLimiter,
    SchoolClass,
    User,
    short_names,
)
from .cards import render_answer, render_question
from .classroom import Classroom, StudentSummary, hardest_notes
from .collections import CollectionPool
from .config import Config
from .external_login import ExternalLogin, ExternalLoginError

logger = logging.getLogger(__name__)

SESSION_COOKIE = "anki_mu_session"
STATIC_DIR = Path(__file__).parent / "static"
PAGE_SIZE = 50
# no look-alike characters, as the passwords are read from paper
EASY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
CARD_TOKEN_SECS = 12 * 3600
# Only the top few queued cards are searched for the card being answered; learning
# cards may have become due since it was shown.
ANSWER_FETCH_LIMIT = 20

# Users' files are never allowed to act as active documents on our origin.
MEDIA_CSP = (
    "default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self';"
    " font-src 'self'; media-src 'self'; sandbox"
)

# Backend calls that Anki's statistics, deck options and card info pages make.
# Never add calls that take a file path or URL: they'd let users read files of the
# server or of each other.
BACKEND_CALLS = {
    "i18nResources": "i18n_resources",
    "graphs": "graphs",
    "getGraphPreferences": "get_graph_preferences",
    "setGraphPreferences": "set_graph_preferences",
    "cardStats": "card_stats",
    "getReviewLogs": "get_review_logs",
    "getDeckConfigsForUpdate": "get_deck_configs_for_update",
    "updateDeckConfigs": "update_deck_configs",
    "getIgnoredBeforeCount": "get_ignored_before_count",
    "getRetentionWorkload": "get_retention_workload",
    "computeFsrsParams": "compute_fsrs_params",
    "computeOptimalRetention": "compute_optimal_retention",
    "evaluateParamsLegacy": "evaluate_params_legacy",
    "getOptimalRetentionParameters": "get_optimal_retention_parameters",
    "simulateFsrsReview": "simulate_fsrs_review",
    "simulateFsrsWorkload": "simulate_fsrs_workload",
    "getConfigBool": "get_config_bool",
}
# These report on or stop an operation that is holding the collection.
CONCURRENT_CALLS = {
    "latestProgress": "latest_progress",
    "setWantsAbort": "set_wants_abort",
}
IGNORED_CALLS = {"deckOptionsReady", "deckOptionsRequireClose"}

SVELTE_CSP_META_RE = re.compile(
    r"<meta http-equiv=\"content-security-policy\" content=\"script-src 'self' "
    r"('sha256-[A-Za-z0-9+/=]+')\">"
)

RATINGS = {
    1: CardAnswer.AGAIN,
    2: CardAnswer.HARD,
    3: CardAnswer.GOOD,
    4: CardAnswer.EASY,
}


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "error") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def _clean(text: object) -> str:
    "Anki wraps variables in bidi isolation marks, which look odd in plain text."
    return re.sub("[\u2068\u2069]", "", str(text))


def _error(message: str, status: int, code: str = "error") -> Response:
    response = jsonify(error=message, code=code)
    response.status_code = status
    return response


# Reading request bodies
##########################################################################


def _body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError("Geçersiz istek.")
    return data


def _str(data: dict[str, Any], key: str, default: str | None = None) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise ApiError(f"Geçersiz değer: {key}")
    return value


def _int(data: dict[str, Any], key: str) -> int:
    # IDs are sent as strings, as JS numbers can't hold all 64 bit integers
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ApiError(f"Geçersiz değer: {key}")
    try:
        result = int(value)
    except ValueError:
        raise ApiError(f"Geçersiz değer: {key}") from None
    if not -(2**63) <= result < 2**63:
        raise ApiError(f"Geçersiz değer: {key}")
    return result


def _opt_bool(data: dict[str, Any], key: str) -> bool | None:
    value = data.get(key)
    if value is not None and not isinstance(value, bool):
        raise ApiError(f"Geçersiz değer: {key}")
    return value


def _str_list(data: dict[str, Any], key: str) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ApiError(f"Geçersiz değer: {key}")
    return value


# Collection helpers
##########################################################################


def _require_deck(col: Collection, deck_id: int) -> DeckId:
    if not col.decks.have(DeckId(deck_id)):
        raise ApiError("Deste bulunamadı.", 404)
    return DeckId(deck_id)


def _scheduler(col: Collection) -> V3Scheduler:
    if not isinstance(col.sched, V3Scheduler):
        raise ApiError("Bu koleksiyonun zamanlayıcısı desteklenmiyor.")
    return col.sched


def _deck_json(node: DeckTreeNode) -> dict[str, Any]:
    return {
        "id": str(node.deck_id),
        "name": node.name,
        "collapsed": node.collapsed,
        "filtered": node.filtered,
        "new": node.new_count,
        "learn": node.learn_count,
        "review": node.review_count,
        "total": node.total_including_children,
        "children": [_deck_json(child) for child in node.children],
    }


def _note_json(col: Collection, note: Note) -> dict[str, Any]:
    notetype = note.note_type()
    assert notetype is not None
    card_ids = note.card_ids()
    deck_id = col.get_card(card_ids[0]).current_deck_id() if card_ids else 1
    return {
        "id": str(note.id),
        "notetype": notetype["name"],
        "deck_id": str(deck_id),
        "fields": [{"name": name, "value": value} for name, value in note.items()],
        "tags": note.tags,
    }


def _set_fields(note: Note, fields: list[str]) -> None:
    if len(fields) != len(note.fields):
        raise ApiError("Alan sayısı not türüyle uyuşmuyor.")
    note.fields = fields


def _counts(col: Collection, queue: QueuedCards) -> dict[str, Any]:
    return {
        "new": queue.new_count,
        "learn": queue.learning_count,
        "review": queue.review_count,
        "undo": _clean(col.undo_status().undo),
    }


def _next_card(col: Collection, deck_id: int) -> dict[str, Any]:
    deck_id = _require_deck(col, deck_id)
    if col.decks.get_current_id() != deck_id:
        col.decks.set_current(deck_id)
    queue = _scheduler(col).get_queued_cards()
    result: dict[str, Any] = {
        "deck": col.decks.name(deck_id),
        "counts": _counts(col, queue),
        "card": None,
    }
    if queue.cards:
        queued = queue.cards[0]
        card = Card(col)
        card._load_from_backend_card(queued.card)
        labels = _scheduler(col).describe_next_states(queued.states)
        result["card"] = {
            "id": str(card.id),
            "note_id": str(card.nid),
            "queue": QueuedCards.Queue.Name(queued.queue).lower(),
            "question": render_question(card),
            "intervals": [_clean(label) for label in labels],
        }
    else:
        info = col.sched.congratulations_info()
        result["finished"] = {
            "next_learn_secs": info.secs_until_next_learn
            if info.learn_remaining
            else 0,
            "new_remaining": info.new_remaining,
            "review_remaining": info.review_remaining,
        }
    return result


def _answer_card(
    col: Collection, deck_id: int, card_id: int, rating: int, millis: int
) -> None:
    deck_id = _require_deck(col, deck_id)
    if rating not in RATINGS:
        raise ApiError("Geçersiz değerlendirme.")
    if col.decks.get_current_id() != deck_id:
        col.decks.set_current(deck_id)
    moved_on = ApiError(
        "Bu kart başka bir pencerede cevaplanmış. Sıradaki kart getirildi.",
        409,
        "stale_card",
    )
    queue = _scheduler(col).get_queued_cards(fetch_limit=ANSWER_FETCH_LIMIT)
    queued = next((c for c in queue.cards if c.card.id == card_id), None)
    if queued is None:
        raise moved_on
    card = Card(col)
    card._load_from_backend_card(queued.card)
    card.start_timer()
    answer = _scheduler(col).build_answer(
        card=card, states=queued.states, rating=RATINGS[rating]
    )
    answer.milliseconds_taken = max(0, min(millis, card.time_limit()))
    try:
        _scheduler(col).answer_card(answer)
    except AnkiException as exc:
        raise moved_on from exc


def _import_counts(log: Any) -> dict[str, int]:
    return {
        "new": len(log.log.new),
        "updated": len(log.log.updated),
        "duplicate": len(log.log.duplicate),
        "failed": len(log.log.conflicting)
        + len(log.log.missing_notetype)
        + len(log.log.missing_deck)
        + len(log.log.empty_first_field),
    }


# App
##########################################################################


def create_app(config: Config) -> Flask:  # noqa: PLR0915
    config.prepare()
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = config.max_upload_mb * 1024 * 1024
    app.json.ensure_ascii = False  # type: ignore[attr-defined]

    accounts = Accounts(config.data_dir / "accounts.db", config.session_days)
    pool = CollectionPool(config.data_dir / "users", config.idle_close_secs)
    classroom = Classroom(accounts, pool, config.data_dir / "packages")
    limiter = LoginLimiter()
    external = (
        ExternalLogin(
            config.external_login_socket,
            config.external_login_prefix,
            config.external_login_name,
        )
        if config.external_login_socket and config.external_login_prefix
        else None
    )

    def is_external(user: User | None) -> bool:
        return bool(external and user and external.handles(user.external_id))

    signer = URLSafeTimedSerializer(config.secret_key(), salt="card-frame")
    app.extensions["anki_accounts"] = accounts
    app.extensions["anki_collections"] = pool

    # Protections that apply to every request
    ######################################################################

    @app.before_request
    def check_request() -> None:
        if not re.fullmatch(r"[\w.\-]+(:\d+)?|\[[0-9a-fA-F:]+\](:\d+)?", request.host):
            abort(400)
        g.user = None
        if token := request.cookies.get(SESSION_COOKIE):
            g.user = accounts.user_for_session(token)
        if request.method in ("GET", "HEAD"):
            return
        # The card frame has an opaque origin, so requests from it are refused here,
        # as are those from other sites.
        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).netloc.lower() != request.host.lower():
            raise ApiError("İstek kaynağı reddedildi.", 403)
        # Forms on other sites can't set a custom header or these content types.
        if (
            request.mimetype not in ("application/json", "application/binary")
            and request.headers.get("X-Requested-With") != "anki"
        ):
            raise ApiError("İstek biçimi reddedildi.", 403)

    @app.after_request
    def add_headers(response: Response) -> Response:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers.setdefault(
            "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"
        )
        if config.secure_cookies:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.errorhandler(ApiError)
    def on_api_error(exc: ApiError) -> Response:
        return _error(str(exc), exc.status, exc.code)

    @app.errorhandler(AccountError)
    def on_account_error(exc: AccountError) -> Response:
        return _error(str(exc), 400)

    @app.errorhandler(NotFoundError)
    def on_not_found(_exc: NotFoundError) -> Response:
        return _error("Kayıt bulunamadı.", 404)

    @app.errorhandler(AnkiException)
    def on_anki_error(exc: AnkiException) -> Response:
        logger.info("%s: %r", request.path, exc)
        return _error(_clean(exc) or "İşlem yapılamadı.", 400)

    @app.errorhandler(HTTPException)
    def on_http_error(exc: HTTPException) -> Response:
        messages = {404: "Sayfa bulunamadı.", 413: "Dosya çok büyük."}
        code = exc.code or 500
        return _error(messages.get(code, "İstek işlenemedi."), code)

    @app.errorhandler(Exception)
    def on_unexpected_error(_exc: Exception) -> Response:
        logger.exception("unhandled error in %s", request.path)
        return _error("Beklenmeyen bir hata oluştu.", 500)

    def must_change_password(user: User) -> bool:
        return (
            user.must_change_password
            and not is_external(user)
            and not (config.student_picker and user.role == "student")
        )

    def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            if g.user is None:
                raise ApiError("Oturum açmanız gerekiyor.", 401, "login_required")
            if must_change_password(g.user):
                raise ApiError(
                    "Önce parolanızı değiştirin.", 403, "password_change_required"
                )
            return view(*args, **kwargs)

        return wrapped

    def admin_required(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        @login_required
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            if not g.user.is_admin:
                raise ApiError("Bu işlem için yönetici olmalısınız.", 403)
            return view(*args, **kwargs)

        return wrapped

    def staff_required(view: Callable[..., Any]) -> Callable[..., Any]:
        """For everything that can make cards; students only study those they're given.

        That includes editing, as adding a cloze to a note makes another card."""

        @wraps(view)
        @login_required
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            if not g.user.is_staff:
                raise ApiError(
                    "Kartları yalnız öğretmenler ekleyip değiştirebilir.", 403
                )
            return view(*args, **kwargs)

        return wrapped

    def is_picked(user: User | None) -> bool:
        "Whether the account can be opened without a password."
        return bool(config.student_picker and user and user.role == "student")

    def refuse_picked() -> None:
        # someone else may have picked the name, so nothing may be lost by it
        if is_picked(g.user):
            raise ApiError("Bu işlemi öğretmeninizden isteyin.", 403)

    # Session
    ######################################################################

    def user_json(user: User) -> dict[str, Any]:
        return {
            "id": user.id,
            "username": user.username,
            "full_name": user.full_name,
            "role": user.role,
            "is_admin": user.is_admin,
            "is_staff": user.is_staff,
            "has_password": user.has_password,
            "external_login": is_external(user),
            "active": user.active,
            "must_change_password": must_change_password(user),
            "created_at": user.created_at,
        }

    def session_json(user: User | None) -> Response:
        data = user_json(user) if user else None
        if data and user and is_picked(user):
            # the full name isn't for whoever happens to pick the account
            [data["full_name"]] = short_names([user.full_name])
            data["username"] = ""
        return jsonify(
            user=data,
            student_picker=config.student_picker,
            app_name=config.app_name,
            external_login_name=external.name if external else None,
            source_url=config.source_url,
            card_token=signer.dumps(user.id) if user else None,
        )

    def start_session(user: User) -> Response:
        response = session_json(user)
        response.set_cookie(
            SESSION_COOKIE,
            accounts.create_session(user.id),
            max_age=config.session_days * 86400,
            httponly=True,
            secure=config.secure_cookies,
            samesite="Lax",
        )
        return response

    @app.get("/api/session")
    def get_session() -> Response:
        return session_json(g.user)

    @app.post("/api/login")
    def login() -> Response:
        data = _body()
        username, password = _str(data, "username"), _str(data, "password")
        address = request.remote_addr or ""
        candidate = accounts.user_by_name(username)
        if limiter.is_blocked(username, address, external=is_external(candidate)):
            raise ApiError(
                "Çok fazla hatalı deneme yapıldı. 10 dakika sonra yeniden deneyin.", 429
            )
        if external and candidate and is_external(candidate):
            assert candidate.external_id is not None
            try:
                user = (
                    candidate
                    if external.verify(candidate.external_id, password)
                    else None
                )
            except ExternalLoginError:
                logger.exception("external login")
                raise ApiError(
                    f"{external.name} parolası şu anda denetlenemiyor."
                    " Biraz sonra yeniden deneyin.",
                    503,
                ) from None
        else:
            user = accounts.check_login(username, password)
        if user is None:
            limiter.record_failure(username, address)
            raise ApiError("Kullanıcı adı veya parola hatalı.", 401, "bad_login")
        limiter.record_success(username, address)
        return start_session(user)

    @app.get("/api/students")
    def pickable_students() -> Response:
        if not config.student_picker:
            abort(404)
        classes = []
        for school_class in accounts.classes():
            students = accounts.students(school_class.id)
            names = short_names([student.full_name for student in students])
            classes.append(
                {
                    "name": school_class.name,
                    "students": [
                        {"id": student.id, "name": name}
                        for student, name in zip(students, names)
                    ],
                }
            )
        return jsonify(classes=classes)

    @app.post("/api/student-login")
    def student_login() -> Response:
        if not config.student_picker:
            abort(404)
        user = accounts.get_user(_int(_body(), "id"))
        if (
            user is None
            or user.role != "student"
            or not user.active
            or not accounts.classes(user.id)
        ):
            raise ApiError("Bu hesapla girilemiyor. Öğretmeninize sorun.", 403)
        return start_session(user)

    @app.post("/api/logout")
    def logout() -> Response:
        if token := request.cookies.get(SESSION_COOKIE):
            accounts.delete_session(token)
        response = jsonify(ok=True)
        response.delete_cookie(SESSION_COOKIE)
        return response

    @app.post("/api/password")
    def change_password() -> Response:
        # deliberately usable while must_change_password is set
        if g.user is None:
            raise ApiError("Oturum açmanız gerekiyor.", 401, "login_required")
        if external and is_external(g.user):
            raise ApiError(f"Parolanızı {external.name} üzerinden değiştirin.")
        refuse_picked()
        data = _body()
        current, new = _str(data, "current"), _str(data, "new")
        address = request.remote_addr or ""
        if limiter.is_blocked(g.user.username, address):
            raise ApiError("Çok fazla hatalı deneme yapıldı.", 429)
        if accounts.check_login(g.user.username, current) is None:
            limiter.record_failure(g.user.username, address)
            raise ApiError("Şu anki parola hatalı.")
        if current == new:
            raise ApiError("Yeni parola eskisinden farklı olmalı.")
        accounts.set_password(g.user.id, new)
        user = accounts.get_user(g.user.id)
        assert user is not None
        return start_session(user)

    # Admin
    ######################################################################

    def class_ids(data: dict[str, Any]) -> list[int]:
        value = data.get("classes", [])
        if not isinstance(value, list) or not all(type(v) is int for v in value):
            raise ApiError("Geçersiz değer: classes")
        return value

    @app.get("/api/users")
    @admin_required
    def list_users() -> Response:
        members = accounts.class_ids_by_user()
        return jsonify(
            users=[
                user_json(user) | {"classes": members.get(user.id, [])}
                for user in accounts.list_users()
            ],
            classes=[{"id": c.id, "name": c.name} for c in accounts.classes()],
        )

    @app.post("/api/users")
    @admin_required
    def create_user() -> Response:
        data = _body()
        classes = class_ids(data)
        user = accounts.create_user(
            _str(data, "username"),
            _str(data, "password"),
            role=_str(data, "role", "student"),
            full_name=_str(data, "full_name", ""),
            must_change_password=True,
        )
        accounts.set_classes(user.id, classes)
        return jsonify(user=user_json(user))

    @app.patch("/api/users/<int:user_id>")
    @admin_required
    def update_user(user_id: int) -> Response:
        data = _body()
        active = _opt_bool(data, "active")
        role = _str(data, "role") if "role" in data else None
        if user_id == g.user.id and (active is False or role not in (None, "admin")):
            raise ApiError("Kendi hesabınızı kapatamaz veya yetkinizi alamazsınız.")
        user = accounts.update_user(user_id, active=active, role=role)
        if "classes" in data:
            accounts.set_classes(user_id, class_ids(data))
        if not user.active:
            pool.close(user_id)
        return jsonify(user=user_json(user))

    @app.post("/api/users/<int:user_id>/password")
    @login_required
    def reset_password(user_id: int) -> Response:
        if user_id == g.user.id:
            raise ApiError("Kendi parolanızı hesap sayfasından değiştirin.")
        if external and is_external(accounts.get_user(user_id)):
            raise ApiError(f"Bu kişinin parolası {external.name} üzerinden değişir.")
        if not g.user.is_admin:
            # teachers can help their own students
            own = {s.id for c in staff_classes() for s in accounts.students(c.id)}
            if user_id not in own:
                raise ApiError("Bu işlem için yetkiniz yok.", 403)
        accounts.set_password(
            user_id, _str(_body(), "password"), must_change_password=True
        )
        return jsonify(ok=True)

    # Classes
    ######################################################################

    def staff_classes() -> list[SchoolClass]:
        "The classes that the signed-in teacher or admin may see."
        if g.user.is_admin:
            return accounts.classes()
        return accounts.classes(g.user.id) if g.user.role == "teacher" else []

    def staff_class(class_id: int) -> SchoolClass:
        for school_class in staff_classes():
            if school_class.id == class_id:
                return school_class
        raise ApiError("Bu sınıf için yetkiniz yok.", 403)

    def summaries(class_id: int, days: int | None) -> list[StudentSummary]:
        packages = {
            p.id: accounts.package_guids(p.id) for p in accounts.packages(class_id)
        }
        return [
            classroom.student_summary(student, packages, days)
            for student in accounts.students(class_id)
        ]

    @app.get("/api/classes")
    @login_required
    def list_classes() -> Response:
        return jsonify(
            classes=[
                {
                    "id": c.id,
                    "name": c.name,
                    "students": len(accounts.students(c.id)),
                    "packages": len(accounts.packages(c.id)),
                }
                for c in staff_classes()
            ]
        )

    @app.post("/api/classes")
    @admin_required
    def create_class() -> Response:
        return jsonify(id=accounts.create_class(_str(_body(), "name")).id)

    @app.get("/api/classes/<int:class_id>")
    @login_required
    def class_report(class_id: int) -> Response:
        school_class = staff_class(class_id)
        # 0 stands for all time
        days = request.args.get("days", 7, type=int)
        if days not in (0, 1, 7, 30):
            raise ApiError("Geçersiz dönem.")
        results = summaries(class_id, days or None)
        counts = accounts.delivery_counts(class_id)
        return jsonify(
            name=school_class.name,
            students=[summary.to_json() for summary in results],
            packages=[
                {
                    "id": p.id,
                    "title": p.title,
                    "cards": p.card_count,
                    "created_at": p.created_at,
                    "uploaded_by": p.uploaded_by,
                    "delivered": counts.get(p.id, (0, 0))[0],
                    "failed": counts.get(p.id, (0, 0))[1],
                }
                for p in accounts.packages(class_id)
            ],
            hardest=[vars(note) for note in hardest_notes(results)],
        )

    @app.post("/api/packages")
    @login_required
    def add_package() -> Response:
        allowed = {c.id for c in staff_classes()}
        chosen = set(request.form.getlist("class_id", type=int))
        if not chosen:
            raise ApiError("En az bir sınıf seçin.")
        if not chosen <= allowed:
            raise ApiError("Bu sınıf için yetkiniz yok.", 403)
        upload = request.files.get("file")
        if upload is None or not (upload.filename or "").lower().endswith(".apkg"):
            raise ApiError("Bir .apkg dosyası seçin.")
        with tempfile.TemporaryDirectory(dir=config.data_dir) as folder:
            path = os.path.join(folder, "import.apkg")
            upload.save(path)
            cards = classroom.add_package(
                path, request.form.get("title", ""), chosen, g.user.id
            )
        return jsonify(cards=cards)

    @app.delete("/api/classes/<int:class_id>/packages/<int:package_id>")
    @login_required
    def delete_package(class_id: int, package_id: int) -> Response:
        staff_class(class_id)
        for package in accounts.packages(class_id):
            if package.id == package_id:
                classroom.delete_package(package)
                return jsonify(ok=True)
        raise ApiError("Deste bulunamadı.", 404)

    @app.post("/api/classes/<int:class_id>/login-cards")
    @login_required
    def login_cards(class_id: int) -> Response:
        """Gives a temporary password to the students who don't have one yet.

        The passwords are only shown this once."""
        school_class = staff_class(class_id)
        cards = []
        for student in accounts.students(class_id):
            if student.has_password:
                continue
            password = "".join(secrets.choice(EASY_ALPHABET) for _ in range(8))
            accounts.set_password(student.id, password, must_change_password=True)
            cards.append(
                {
                    "name": student.full_name,
                    "username": student.username,
                    "password": password,
                }
            )
        return jsonify(class_name=school_class.name, cards=cards)

    # Decks
    ######################################################################

    @app.get("/api/decks")
    @login_required
    def list_decks() -> Response:
        classroom.deliver(g.user.id)
        with pool.use(g.user.id) as col:
            tree = col.sched.deck_due_tree()
            return jsonify(
                decks=[_deck_json(node) for node in tree.children],
                studied_today=_clean(col.studied_today()),
                undo=_clean(col.undo_status().undo),
            )

    @app.post("/api/decks")
    @staff_required
    def create_deck() -> Response:
        name = _str(_body(), "name").strip()
        if not name:
            raise ApiError("Deste adı boş olamaz.")
        with pool.use(g.user.id) as col:
            if col.decks.id_for_name(name):
                raise ApiError("Bu adla bir deste zaten var.")
            return jsonify(id=str(col.decks.add_normal_deck_with_name(name).id))

    @app.patch("/api/decks/<int:deck_id>")
    @login_required
    def update_deck(deck_id: int) -> Response:
        data = _body()
        with pool.use(g.user.id) as col:
            did = _require_deck(col, deck_id)
            if "name" in data:
                refuse_picked()
                name = _str(data, "name").strip()
                if not name:
                    raise ApiError("Deste adı boş olamaz.")
                col.decks.rename(did, name)
            if (collapsed := _opt_bool(data, "collapsed")) is not None:
                from anki.decks import DeckCollapseScope

                col.decks.set_collapsed(did, collapsed, DeckCollapseScope.REVIEWER)
        return jsonify(ok=True)

    @app.delete("/api/decks/<int:deck_id>")
    @login_required
    def delete_deck(deck_id: int) -> Response:
        refuse_picked()
        with pool.use(g.user.id) as col:
            out = col.decks.remove([_require_deck(col, deck_id)])
        return jsonify(removed_cards=out.count)

    # Studying
    ######################################################################

    @app.post("/api/study/next")
    @login_required
    def study_next() -> Response:
        with pool.use(g.user.id) as col:
            return jsonify(_next_card(col, _int(_body(), "deck_id")))

    @app.post("/api/study/reveal")
    @login_required
    def study_reveal() -> Response:
        data = _body()
        with pool.use(g.user.id) as col:
            card = col.get_card(CardId(_int(data, "card_id")))
            return jsonify(render_answer(card, _str(data, "typed", "")[:5000]))

    @app.post("/api/study/answer")
    @login_required
    def study_answer() -> Response:
        data = _body()
        deck_id = _int(data, "deck_id")
        with pool.use(g.user.id) as col:
            _answer_card(
                col,
                deck_id,
                _int(data, "card_id"),
                _int(data, "rating"),
                _int(data, "millis"),
            )
            return jsonify(_next_card(col, deck_id))

    @app.post("/api/cards/action")
    @login_required
    def card_action() -> Response:
        data = _body()
        card_id = CardId(_int(data, "card_id"))
        with pool.use(g.user.id) as col:
            col.get_card(card_id)
            match _str(data, "action"):
                case "bury":
                    col.sched.bury_cards([card_id])
                case "suspend":
                    col.sched.suspend_cards([card_id])
                case "unsuspend":
                    col.sched.unsuspend_cards([card_id])
                case "move":
                    deck_id = _require_deck(col, _int(data, "deck_id"))
                    col.set_deck([card_id], deck_id)
                case _:
                    raise ApiError("Bilinmeyen işlem.")
        return jsonify(ok=True)

    @app.post("/api/undo")
    @login_required
    def undo() -> Response:
        with pool.use(g.user.id) as col:
            if not col.undo_status().undo:
                raise ApiError("Geri alınacak işlem yok.")
            return jsonify(undone=_clean(col.undo().operation))

    # Notes
    ######################################################################

    @app.get("/api/notetypes")
    @login_required
    def notetypes() -> Response:
        with pool.use(g.user.id) as col:
            defaults = col.defaults_for_adding(current_review_card=None)
            return jsonify(
                notetypes=[
                    {
                        "id": str(nt["id"]),
                        "name": nt["name"],
                        "fields": [f["name"] for f in nt["flds"]],
                        "cloze": nt["type"] == 1,
                    }
                    for nt in col.models.all()
                ],
                decks=[
                    {"id": str(d.id), "name": d.name}
                    for d in col.decks.all_names_and_ids(include_filtered=False)
                ],
                default_notetype=str(defaults.notetype_id),
                default_deck=str(defaults.deck_id),
            )

    @app.post("/api/notes")
    @staff_required
    def add_note() -> Response:
        data = _body()
        with pool.use(g.user.id) as col:
            notetype = col.models.get(NotetypeId(_int(data, "notetype_id")))
            if not notetype:
                raise ApiError("Not türü bulunamadı.", 404)
            deck_id = _require_deck(col, _int(data, "deck_id"))
            note = col.new_note(notetype)
            _set_fields(note, _str_list(data, "fields"))
            note.tags = _str_list(data, "tags")
            problem = note.fields_check()
            # duplicates are allowed, as in the desktop version
            if problem not in (0, 2):
                raise ApiError(
                    {
                        1: "İlk alan boş bırakılamaz.",
                        3: "Boşluk doldurma işareti eksik. Metni seçip [...] düğmesine basın.",
                        4: "Boşluk doldurma işareti bu not türünde kullanılamaz.",
                        5: "Boşluk doldurma işareti yanlış alanda.",
                    }.get(problem, "Not eklenemedi.")
                )
            added = col.add_note(note, deck_id).count
            return jsonify(id=str(note.id), cards=added, duplicate=problem == 2)

    @app.get("/api/notes/<int:note_id>")
    @login_required
    def get_note(note_id: int) -> Response:
        with pool.use(g.user.id) as col:
            return jsonify(_note_json(col, col.get_note(NoteId(note_id))))

    @app.put("/api/notes/<int:note_id>")
    @staff_required
    def update_note(note_id: int) -> Response:
        data = _body()
        with pool.use(g.user.id) as col:
            note = col.get_note(NoteId(note_id))
            _set_fields(note, _str_list(data, "fields"))
            note.tags = _str_list(data, "tags")
            if note.fields_check() == 1:
                raise ApiError("İlk alan boş bırakılamaz.")
            col.update_note(note)
        return jsonify(ok=True)

    @app.delete("/api/notes/<int:note_id>")
    @login_required
    def delete_note(note_id: int) -> Response:
        refuse_picked()
        with pool.use(g.user.id) as col:
            return jsonify(removed=col.remove_notes([NoteId(note_id)]).count)

    @app.get("/api/cards")
    @login_required
    def find_cards() -> Response:
        offset = max(0, request.args.get("offset", 0, type=int))
        with pool.use(g.user.id) as col:
            ids = col.find_cards(request.args.get("q", ""), order="c.id desc")
            cards = []
            for card_id in ids[offset : offset + PAGE_SIZE]:
                card = col.get_card(card_id)
                note = card.note()
                cards.append(
                    {
                        "id": str(card.id),
                        "note_id": str(card.nid),
                        "text": strip_html_media(note.fields[0])[:200],
                        "back": strip_html_media(" / ".join(note.fields[1:]))[:200],
                        "deck": col.decks.name(card.current_deck_id()),
                        "template": card.template()["name"],
                        "suspended": card.queue == -1,
                    }
                )
        return jsonify(cards=cards, total=len(ids), page_size=PAGE_SIZE)

    # Files
    ######################################################################

    @app.post("/api/media")
    @staff_required
    def add_media() -> Response:
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            raise ApiError("Dosya seçilmedi.")
        limit = config.max_media_mb * 1024 * 1024
        data = upload.stream.read(limit + 1)
        if len(data) > limit:
            raise ApiError(f"Dosya {config.max_media_mb} MB'den büyük olamaz.", 413)
        with pool.use(g.user.id) as col:
            # the backend normalizes the name, and never overwrites a different file
            name = col.media.write_data(os.path.basename(upload.filename), data)
        return jsonify(name=name)

    @app.post("/api/import")
    @staff_required
    def import_file() -> Response:
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            raise ApiError("Dosya seçilmedi.")
        ext = os.path.splitext(upload.filename)[1].lower()
        if ext not in (".apkg", ".csv", ".tsv", ".txt"):
            raise ApiError("Yalnızca .apkg, .csv, .tsv ve .txt dosyaları yüklenebilir.")
        with tempfile.TemporaryDirectory(dir=config.data_dir) as folder:
            path = os.path.join(folder, f"import{ext}")
            upload.save(path)
            with pool.use(g.user.id) as col:
                if ext == ".apkg":
                    log = col.import_anki_package(
                        ImportAnkiPackageRequest(
                            package_path=path,
                            options=ImportAnkiPackageOptions(
                                with_scheduling=request.form.get("scheduling") == "1",
                                with_deck_configs=False,
                            ),
                        )
                    )
                else:
                    metadata = col.get_csv_metadata(path=path, delimiter=None)
                    if deck := request.form.get("deck_id"):
                        metadata.deck_id = _require_deck(
                            col, _int({"deck_id": deck}, "deck_id")
                        )
                    log = col.import_csv(ImportCsvRequest(path=path, metadata=metadata))
        return jsonify(_import_counts(log))

    @app.get("/api/decks/<int:deck_id>/export")
    @login_required
    def export_deck(deck_id: int) -> Response:
        # The folder is removed right away; the open handle keeps the data readable.
        with tempfile.TemporaryDirectory(dir=config.data_dir) as folder:
            path = os.path.join(folder, "export.apkg")
            with pool.use(g.user.id) as col:
                did = _require_deck(col, deck_id)
                name = col.decks.name(did)
                col.export_anki_package(
                    out_path=path,
                    options=ExportAnkiPackageOptions(
                        with_scheduling=request.args.get("scheduling") == "1",
                        with_deck_configs=False,
                        with_media=True,
                        legacy=False,
                    ),
                    limit=DeckIdLimit(did),
                )
            spool = tempfile.TemporaryFile()
            with open(path, "rb") as file:
                while chunk := file.read(1024 * 1024):
                    spool.write(chunk)
            spool.seek(0)
        filename = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", name) or "deste"
        return flask.send_file(
            spool,
            mimetype="application/octet-stream",
            as_attachment=True,
            download_name=f"{filename}.apkg",
        )

    # The card frame
    ######################################################################
    # Card templates may contain any JS, including that of shared decks. They're shown
    # in a sandboxed frame with an opaque origin, which has no access to our cookies,
    # DOM or API. As such a frame doesn't send cookies, a signed link in the path
    # grants it access to the user's media instead.

    @app.get("/card/<token>/")
    def card_frame(token: str) -> Response:
        user_for_card_token(token)
        response = flask.send_file(STATIC_DIR / "card.html", mimetype="text/html")
        # 'self' doesn't match anything in a frame with an opaque origin
        host = request.host_url
        response.headers["Content-Security-Policy"] = "; ".join(
            (
                "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox",
                "default-src 'none'",
                f"script-src {host} 'unsafe-inline' 'unsafe-eval'",
                f"style-src {host} 'unsafe-inline'",
                f"img-src {host} data: blob:",
                f"font-src {host} data:",
                f"media-src {host} data: blob:",
                "connect-src 'none'",
                "base-uri 'none'",
                "form-action 'none'",
                "frame-ancestors 'self'",
            )
        )
        return response

    @app.get("/card/<token>/<path:name>")
    def card_media(token: str, name: str) -> Response:
        user = user_for_card_token(token)
        path = safe_join(str(pool.media_dir(user.id)), name)
        # the media folder is flat
        if path is None or "/" in name or "\\" in name or not os.path.isfile(path):
            abort(404)
        response = flask.send_file(
            path, mimetype=_mime_for_path(path), conditional=True, max_age=3600
        )
        response.headers["Content-Security-Policy"] = MEDIA_CSP
        # fonts are loaded with CORS, and the frame's origin is opaque
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Cache-Control"] = "private, max-age=3600"
        return response

    def user_for_card_token(token: str) -> User:
        try:
            user_id = signer.loads(token, max_age=CARD_TOKEN_SECS)
        except BadData:
            abort(404)
        user = accounts.get_user(user_id)
        if user is None or not user.active:
            abort(404)
        return user

    # Anki's own pages: statistics, deck options and card info
    ######################################################################

    assets = str(config.assets_dir)
    svelte_index = (config.assets_dir / "sveltekit" / "index.html").read_text("utf8")
    svelte_hash = SVELTE_CSP_META_RE.search(svelte_index)
    if svelte_hash is None:
        raise RuntimeError(
            "unexpected SvelteKit index page; is the Anki version right?"
        )
    svelte_index = SVELTE_CSP_META_RE.sub("", svelte_index)

    def asset(name: str, immutable: bool = False) -> Response:
        path = safe_join(assets, name)
        if path is None or not os.path.isfile(path):
            abort(404)
        response = flask.send_file(path, mimetype=_mime_for_path(path))
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable"
            if immutable
            else "public, max-age=3600"
        )
        return response

    @app.get("/_app/<path:name>")
    def svelte_asset(name: str) -> Response:
        return asset(f"sveltekit/_app/{name}", immutable="immutable/" in name)

    @app.get("/_anki/<any(js, css, imgs):folder>/<path:name>")
    def legacy_asset(folder: str, name: str) -> Response:
        return asset(f"{folder}/{name}")

    @app.get("/graphs")
    @app.get("/deck-options/<int:item_id>")
    @app.get("/card-info/<int:item_id>")
    @login_required
    def svelte_page(item_id: int = 0) -> Response:
        response = Response(svelte_index, mimetype="text/html")
        host = request.host_url
        response.headers["Content-Security-Policy"] = (
            f"script-src {host}_app/ {host}_anki/ {svelte_hash[1]}; object-src 'none';"
            " base-uri 'self'; form-action 'none'; frame-ancestors 'self'"
        )
        return response

    @app.post("/_anki/<name>")
    @login_required
    def backend_call(name: str) -> Response:
        if name == "updateDeckConfigs":
            refuse_picked()
        data = request.get_data()
        output = b""
        if method := CONCURRENT_CALLS.get(name):
            if col := pool.peek(g.user.id):
                output = getattr(col._backend, f"{method}_raw")(data)
            elif name == "latestProgress":
                output = Progress().SerializeToString()
        elif name == "getConfigJson":
            key = generic_pb2.String.FromString(data).val
            with pool.use(g.user.id) as col:
                value = col.get_config(key)
            output = generic_pb2.Json(json=to_json_bytes(value)).SerializeToString()
        elif method := BACKEND_CALLS.get(name):
            with pool.use(g.user.id) as col:
                output = getattr(col._backend, f"{method}_raw")(data)
        elif name not in IGNORED_CALLS:
            abort(404)
        return Response(output, mimetype="application/binary")

    # Our own page
    ######################################################################

    @app.get("/")
    def index() -> Response:
        response = flask.send_file(STATIC_DIR / "index.html", mimetype="text/html")
        host = request.host_url
        # Field content is shown in the editor, so only our own script path is allowed;
        # 'self' would include JS that a deck placed in the media folder.
        response.headers["Content-Security-Policy"] = "; ".join(
            (
                "default-src 'none'",
                f"script-src {host}static/",
                "style-src 'self' 'unsafe-inline'",
                "img-src 'self' data:",
                "font-src 'self'",
                "connect-src 'self'",
                "frame-src 'self'",
                "base-uri 'none'",
                "form-action 'none'",
                "frame-ancestors 'none'",
            )
        )
        return response

    @app.get("/static/<path:name>")
    def static_file(name: str) -> Response:
        response = flask.send_from_directory(STATIC_DIR, name)
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/favicon.ico")
    def favicon() -> Response:
        return asset("imgs/favicon.ico")

    @app.get("/healthz")
    def healthz() -> Response:
        return jsonify(ok=True)

    return app


def _mime_for_path(path: str) -> str:
    # don't depend on the system's MIME database for types the pages rely on
    known = {
        ".css": "text/css",
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".svg": "image/svg+xml",
        ".webp": "image/webp",
        ".woff": "font/woff",
        ".woff2": "font/woff2",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".ogg": "audio/ogg",
        ".opus": "audio/ogg",
    }
    ext = os.path.splitext(path)[1].lower()
    return known.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"
