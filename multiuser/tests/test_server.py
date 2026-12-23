# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import io
import json
import shutil
import socketserver
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from anki_multiuser.accounts import AccountError, LoginLimiter
from anki_multiuser.app import BACKEND_CALLS, create_app
from anki_multiuser.config import Config
from flask import Flask
from flask.testing import FlaskClient

from anki import generic_pb2

PASSWORD = "test-parolasi"
FORM = {"X-Requested-With": "anki"}
BINARY = {"Content-Type": "application/binary"}


@pytest.fixture
def app(tmp_path: Path) -> Iterator[Flask]:
    app = create_app(Config(data_dir=tmp_path))
    accounts = app.extensions["anki_accounts"]
    accounts.create_user("mudur", PASSWORD, role="admin")
    # students can't add cards, which most of these tests do
    accounts.create_user("ali", PASSWORD, role="teacher")
    accounts.create_user("ayse", PASSWORD, role="teacher")
    yield app
    app.extensions["anki_collections"].shutdown()


def sign_in(app: Flask, username: str, password: str = PASSWORD) -> FlaskClient:
    client = app.test_client()
    response = client.post(
        "/api/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return client


def token(client: FlaskClient) -> str:
    return client.get("/api/session").json["card_token"]


def add_note(client: FlaskClient, *fields: str, notetype: int = 0) -> dict[str, Any]:
    info = client.get("/api/notetypes").json
    response = client.post(
        "/api/notes",
        json={
            "notetype_id": info["notetypes"][notetype]["id"],
            "deck_id": info["default_deck"],
            "fields": list(fields),
            "tags": [],
        },
    )
    assert response.status_code == 200, response.text
    return response.json | {"deck_id": info["default_deck"]}


def basic(client: FlaskClient) -> int:
    "Index of the plain front/back notetype."
    types = client.get("/api/notetypes").json["notetypes"]
    return next(
        i for i, t in enumerate(types) if len(t["fields"]) == 2 and not t["cloze"]
    )


def upload(client: FlaskClient, path: str, name: str, data: bytes, **form: str) -> Any:
    return client.post(
        path, data={"file": (io.BytesIO(data), name), **form}, headers=FORM
    )


# Isolation between users
##########################################################################


def test_users_only_see_their_own_notes(app: Flask) -> None:
    ali, ayse = sign_in(app, "ali"), sign_in(app, "ayse")
    note = add_note(ali, "gizli soru", "gizli cevap", notetype=basic(ali))

    assert ali.get("/api/cards").json["total"] == 1
    assert ayse.get("/api/cards").json["total"] == 0
    url = f"/api/notes/{note['id']}"
    assert ali.get(url).status_code == 200
    assert ayse.get(url).status_code == 404
    assert ayse.put(url, json={"fields": ["x", "y"], "tags": []}).status_code == 404
    ayse.delete(url, headers=FORM)
    assert ali.get(url).json["fields"][0]["value"] == "gizli soru"


def test_media_is_only_served_with_the_owners_link(app: Flask) -> None:
    ali, ayse = sign_in(app, "ali"), sign_in(app, "ayse")
    name = upload(ali, "/api/media", "resim.svg", b"<svg/>").json["name"]
    owned = ali.get(f"/card/{token(ali)}/{name}")
    assert owned.data == b"<svg/>"
    assert "sandbox" in owned.headers["Content-Security-Policy"]
    assert ali.get(f"/card/{token(ayse)}/{name}").status_code == 404
    assert ali.get(f"/card/{token(ali)}x/{name}").status_code == 404
    for path in ("../collection.anki2", "%2e%2e%2fcollection.anki2", "..%5Cx"):
        assert ali.get(f"/card/{token(ali)}/{path}").status_code == 404


def test_uploaded_names_stay_in_the_media_folder(app: Flask, tmp_path: Path) -> None:
    ali = sign_in(app, "ali")
    name = upload(ali, "/api/media", "../../../kacak.txt", b"x").json["name"]
    assert "/" not in name
    assert not list(tmp_path.glob("kacak*"))
    assert len(list(tmp_path.rglob("*kacak*"))) == 1


def test_calls_that_take_paths_are_not_exposed(app: Flask) -> None:
    ali = sign_in(app, "ali")
    for name in (
        "addMediaFromPath",
        "addMediaFromUrl",
        "importCsv",
        "getCsvMetadata",
        "importAnkiPackage",
        "exportAnkiPackage",
        "getAbsoluteMediaPath",
        "getImageForOcclusion",
        "openCollection",
        "setConfigJson",
    ):
        assert name not in BACKEND_CALLS
        response = ali.post(f"/_anki/{name}", data=b"", headers=BINARY)
        assert response.status_code == 404


def test_latex_is_never_run(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    import anki.latex

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("LaTeX was run")

    monkeypatch.setattr(anki.latex, "call", fail)
    ali = sign_in(app, "ali")
    note = add_note(
        ali, r"[latex]\input{/etc/passwd}[/latex]", "b", notetype=basic(ali)
    )
    with app.extensions["anki_collections"].use(2) as col:
        from anki.config import Config as AnkiConfig

        assert col.note_count() == 1
        col.set_config_bool(AnkiConfig.Bool.RENDER_LATEX, True)
    card = ali.post("/api/study/next", json={"deck_id": note["deck_id"]}).json["card"]
    assert "LaTeX" in card["question"]["html"]


# Accounts
##########################################################################


def test_everything_requires_login(app: Flask) -> None:
    public = {
        "/",
        "/api/session",
        "/api/login",
        "/api/logout",
        "/favicon.ico",
        "/healthz",
        "/_app/<path:name>",
        "/_anki/<any(js, css, imgs):folder>/<path:name>",
        "/static/<path:name>",
        # these are off unless students sign in by name
        "/api/students",
        "/api/student-login",
        # these check a signed link instead
        "/card/<token>/",
        "/card/<token>/<path:name>",
    }
    client = app.test_client()
    checked = 0
    for rule in app.url_map.iter_rules():
        if rule.rule in public:
            continue
        url = rule.rule
        for argument in rule.arguments:
            url = url.replace(f"<int:{argument}>", "1").replace(
                f"<{argument}>", "graphs"
            )
        for method in (rule.methods or set()) - {"HEAD", "OPTIONS"}:
            response = client.open(url, method=method, headers=FORM)
            assert response.status_code == 401, f"{method} {url}"
            checked += 1
    assert checked > 20


def test_only_admins_manage_users(app: Flask) -> None:
    ali = sign_in(app, "ali")
    assert ali.get("/api/users").status_code == 403
    assert ali.post("/api/users", json={}).status_code == 403
    assert ali.patch("/api/users/2", json={"role": "admin"}).status_code == 403
    assert ali.post("/api/users/3/password", json={}).status_code == 403


def test_new_user_must_replace_the_temporary_password(app: Flask) -> None:
    admin = sign_in(app, "mudur")
    data = {"username": "veli", "password": "gecici-parola"}
    assert admin.post("/api/users", json=data).status_code == 200
    assert admin.post("/api/users", json=data).status_code == 400

    veli = sign_in(app, "veli", "gecici-parola")
    blocked = veli.get("/api/decks")
    assert blocked.json["code"] == "password_change_required"
    change = {"current": "gecici-parola", "new": "yeni-parolam"}
    assert veli.post("/api/password", json=change).status_code == 200
    assert veli.get("/api/decks").status_code == 200


def test_closing_an_account_ends_access_but_keeps_cards(app: Flask) -> None:
    admin, ali = sign_in(app, "mudur"), sign_in(app, "ali")
    add_note(ali, "a", "b", notetype=basic(ali))
    link = f"/card/{token(ali)}/"
    assert ali.get(link).status_code == 200

    assert admin.patch("/api/users/2", json={"active": False}).status_code == 200
    assert ali.get("/api/decks").status_code == 401
    assert ali.get(link).status_code == 404
    login = {"username": "ali", "password": PASSWORD}
    assert app.test_client().post("/api/login", json=login).status_code == 401

    admin.patch("/api/users/2", json={"active": True})
    assert sign_in(app, "ali").get("/api/cards").json["total"] == 1


def test_password_reset_signs_the_user_out(app: Flask) -> None:
    admin, ali = sign_in(app, "mudur"), sign_in(app, "ali")
    reset = {"password": "sifirlanmis"}
    assert admin.post("/api/users/2/password", json=reset).status_code == 200
    assert ali.get("/api/decks").status_code == 401
    assert sign_in(app, "ali", "sifirlanmis").get("/api/decks").status_code == 403


def test_last_admin_is_kept(app: Flask) -> None:
    accounts = app.extensions["anki_accounts"]
    with pytest.raises(AccountError):
        accounts.update_user(1, role="student")
    assert accounts.get_user(1).is_admin
    assert (
        sign_in(app, "mudur").patch("/api/users/1", json={"active": False}).status_code
        == 400
    )


def test_usernames_that_look_alike_are_refused(app: Flask) -> None:
    accounts = app.extensions["anki_accounts"]
    for name in ("ALI", "ALİ", "alı"):
        with pytest.raises(AccountError):
            accounts.create_user(name, PASSWORD)


def test_password_guessing_is_limited(app: Flask) -> None:
    client = app.test_client()
    wrong = {"username": "ali", "password": "yanlis-parola"}
    for _ in range(LoginLimiter.MAX_PER_ACCOUNT):
        assert client.post("/api/login", json=wrong).status_code == 401
    right = {"username": "ali", "password": PASSWORD}
    assert client.post("/api/login", json=right).status_code == 429
    # classmates behind the same address can still sign in
    sign_in(app, "ayse")


def test_requests_from_elsewhere_are_refused(app: Flask) -> None:
    ali = sign_in(app, "ali")
    deck = {"name": "x"}
    # "null" is what the sandboxed card frame sends
    for origin in ("https://kotu.example", "null"):
        response = ali.post("/api/decks", json=deck, headers={"Origin": origin})
        assert response.status_code == 403
    assert ali.post("/api/decks", data={"name": "x"}).status_code == 403
    same = {"Origin": "http://localhost"}
    assert ali.post("/api/decks", json=deck, headers=same).status_code == 200


# Studying
##########################################################################


def test_study_flow(app: Flask) -> None:
    ali = sign_in(app, "ali")
    kind = basic(ali)
    deck_id = add_note(ali, "bir", "one", notetype=kind)["deck_id"]
    add_note(ali, "iki", "two", notetype=kind)

    first = ali.post("/api/study/next", json={"deck_id": deck_id}).json
    assert first["counts"]["new"] == 2
    assert len(first["card"]["intervals"]) == 4
    card_id = first["card"]["id"]
    shown = ali.post("/api/study/reveal", json={"card_id": card_id}).json
    assert "one" in shown["html"]

    answer = {"deck_id": deck_id, "card_id": card_id, "rating": 4, "millis": 1500}
    second = ali.post("/api/study/answer", json=answer).json
    assert second["card"]["id"] != card_id
    assert second["counts"]["new"] == 1

    # answering the same card again, e.g. from a second tab
    stale = ali.post("/api/study/answer", json=answer)
    assert (stale.status_code, stale.json["code"]) == (409, "stale_card")

    assert ali.post("/api/undo", headers=FORM).status_code == 200
    again = ali.post("/api/study/next", json={"deck_id": deck_id}).json
    assert again["card"]["id"] == card_id
    assert again["counts"]["new"] == 2


def test_studying_does_not_affect_other_users(app: Flask) -> None:
    clients = [sign_in(app, name) for name in ("ali", "ayse")]
    errors: list[Exception] = []

    def work(client: FlaskClient) -> None:
        try:
            kind = basic(client)
            for i in range(5):
                deck_id = add_note(client, f"soru {i}", "c", notetype=kind)["deck_id"]
            state = client.post("/api/study/next", json={"deck_id": deck_id}).json
            for _ in range(5):
                answer = {
                    "deck_id": deck_id,
                    "card_id": state["card"]["id"],
                    "rating": 4,
                    "millis": 1,
                }
                state = client.post("/api/study/answer", json=answer).json
            assert state["card"] is None
            assert "finished" in state
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(c,)) for c in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    for client in clients:
        assert client.get("/api/cards").json["total"] == 5


def test_typed_answers(app: Flask) -> None:
    ali = sign_in(app, "ali")
    types = ali.get("/api/notetypes").json["notetypes"]
    with app.extensions["anki_collections"].use(2) as col:
        kind = next(
            i
            for i, t in enumerate(types)
            if "{{type:"
            in "".join(x["qfmt"] for x in col.models.get(int(t["id"]))["tmpls"])
        )
    deck_id = add_note(ali, "soru", "cevap", notetype=kind)["deck_id"]
    card = ali.post("/api/study/next", json={"deck_id": deck_id}).json["card"]
    assert "id=typeans" in card["question"]["html"]
    assert "cevap" not in card["question"]["html"]
    reveal = {"card_id": card["id"], "typed": "<b>ceva"}
    html = ali.post("/api/study/reveal", json=reveal).json["html"]
    assert "typeBad" in html
    assert "<b>ceva" not in html
    assert "[[type:" not in html


# Files and Anki's pages
##########################################################################


def test_export_can_be_imported_by_another_user(app: Flask) -> None:
    ali, ayse = sign_in(app, "ali"), sign_in(app, "ayse")
    image = upload(ali, "/api/media", "kedi.png", b"\x89PNG kedi").json["name"]
    note = add_note(ali, f'<img src="{image}">', "kedi", notetype=basic(ali))
    package = ali.get(f"/api/decks/{note['deck_id']}/export")
    assert package.status_code == 200
    assert ".apkg" in package.headers["Content-Disposition"]

    log = upload(ayse, "/api/import", "deste.apkg", package.data).json
    assert log["new"] == 1
    assert ayse.get("/api/cards").json["total"] == 1
    assert ayse.get(f"/card/{token(ayse)}/{image}").data == b"\x89PNG kedi"


def test_csv_import(app: Flask, tmp_path: Path) -> None:
    ali = sign_in(app, "ali")
    deck_id = ali.post("/api/decks", json={"name": "Kelimeler"}).json["id"]
    data = "elma;apple\narmut;pear\n".encode()
    log = upload(ali, "/api/import", "k.csv", data, deck_id=deck_id).json
    assert log["new"] == 2
    cards = ali.get("/api/cards?q=deck:Kelimeler").json["cards"]
    assert {c["text"] for c in cards} == {"elma", "armut"}
    assert not list(tmp_path.glob("tmp*"))


def test_bad_import_is_reported(app: Flask) -> None:
    ali = sign_in(app, "ali")
    assert upload(ali, "/api/import", "x.apkg", b"bozuk").status_code == 400
    assert upload(ali, "/api/import", "x.colpkg", b"").status_code == 400
    assert ali.get("/api/decks").status_code == 200


def test_anki_pages(app: Flask) -> None:
    ali = sign_in(app, "ali")
    page = ali.get("/graphs")
    csp = page.headers["Content-Security-Policy"]
    assert "sha256-" in csp and "unsafe" not in csp
    assert "http-equiv" not in page.text
    key = generic_pb2.String(val="yok").SerializeToString()
    value = ali.post("/_anki/getConfigJson", data=key, headers=BINARY)
    assert generic_pb2.Json.FromString(value.data).json == b"null"
    for name in ("getGraphPreferences", "latestProgress", "deckOptionsReady"):
        assert ali.post(f"/_anki/{name}", data=b"", headers=BINARY).status_code == 200


def test_idle_collections_are_closed_and_reopened(app: Flask) -> None:
    ali = sign_in(app, "ali")
    add_note(ali, "a", "b", notetype=basic(ali))
    pool = app.extensions["anki_collections"]
    pool.close_idle()
    assert pool.peek(2) is not None
    pool._idle_close_secs = -1
    pool.close_idle()
    assert pool.peek(2) is None
    assert ali.get("/api/cards").json["total"] == 1


# Passwords of another system
##########################################################################


@pytest.fixture
def external_app(tmp_path: Path) -> Iterator[tuple[Flask, dict[str, str]]]:
    "The other system knows the passwords in the returned dict."
    passwords = {"7": "okul-parolasi"}
    # the path of a socket can't be as long as tmp_path
    folder = tempfile.mkdtemp(dir="/tmp")

    class Helper(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            data = json.loads(self.rfile.readline())
            ok = passwords.get(data["id"]) == data["password"]
            self.wfile.write(b"1\n" if ok else b"0\n")

    server = socketserver.ThreadingUnixStreamServer(f"{folder}/s", Helper)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app = create_app(
        Config(
            data_dir=tmp_path,
            external_login_socket=f"{folder}/s",
            external_login_prefix="okul:ogretmen:",
            external_login_name="Okul",
        )
    )
    accounts = app.extensions["anki_accounts"]
    accounts.create_user("mudur", PASSWORD, role="admin")
    accounts.create_user("salih", None, role="teacher", external_id="okul:ogretmen:7")
    accounts.create_user("ali", None, external_id="okul:talebe:7")
    yield app, passwords
    server.shutdown()
    server.server_close()
    app.extensions["anki_collections"].shutdown()
    shutil.rmtree(folder)


def login_status(app: Flask, username: str, password: str, address: str = "") -> int:
    return (
        app.test_client()
        .post(
            "/api/login",
            json={"username": username, "password": password},
            environ_base={"REMOTE_ADDR": address or "127.0.0.1"},
        )
        .status_code
    )


def test_teacher_signs_in_with_the_password_of_the_other_system(
    external_app: tuple[Flask, dict[str, str]],
) -> None:
    app, passwords = external_app
    teacher = sign_in(app, "Salih", "okul-parolasi")
    assert teacher.get("/api/classes").status_code == 200
    assert login_status(app, "salih", "yanlis-parola") == 401

    passwords["7"] = "degisen-parola"
    assert login_status(app, "salih", "okul-parolasi") == 401
    assert login_status(app, "salih", "degisen-parola") == 200


def test_other_accounts_keep_their_own_password(
    external_app: tuple[Flask, dict[str, str]],
) -> None:
    app, _ = external_app
    assert login_status(app, "mudur", PASSWORD) == 200
    # the same number, but not a teacher
    assert login_status(app, "ali", "okul-parolasi") == 401


def test_external_password_cannot_be_replaced_here(
    external_app: tuple[Flask, dict[str, str]],
) -> None:
    app, _ = external_app
    admin, teacher = sign_in(app, "mudur"), sign_in(app, "salih", "okul-parolasi")
    user_id = teacher.get("/api/session").json["user"]["id"]
    body = {"password": "baska-parola"}
    assert admin.post(f"/api/users/{user_id}/password", json=body).status_code == 400
    change = {"current": "okul-parolasi", "new": "baska-parola"}
    assert teacher.post("/api/password", json=change).status_code == 400
    assert login_status(app, "salih", "baska-parola") == 401


def test_closed_account_stays_closed(
    external_app: tuple[Flask, dict[str, str]],
) -> None:
    app, _ = external_app
    accounts = app.extensions["anki_accounts"]
    accounts.update_user(accounts.user_by_name("salih").id, active=False)
    assert login_status(app, "salih", "okul-parolasi") == 401


def test_guessing_external_passwords_is_limited_across_addresses(
    external_app: tuple[Flask, dict[str, str]],
) -> None:
    app, _ = external_app
    for number in range(LoginLimiter.MAX_PER_EXTERNAL_ACCOUNT):
        assert login_status(app, "salih", "yanlis", f"192.0.2.{number}") == 401
    assert login_status(app, "salih", "okul-parolasi", "192.0.2.99") == 429
    assert login_status(app, "mudur", PASSWORD, "192.0.2.99") == 200


def test_unreachable_helper_is_not_a_wrong_password(tmp_path: Path) -> None:
    app = create_app(
        Config(
            data_dir=tmp_path,
            external_login_socket="/tmp/yok/s",
            external_login_prefix="okul:",
            external_login_name="Okul",
        )
    )
    app.extensions["anki_accounts"].create_user("salih", None, external_id="okul:7")
    assert login_status(app, "salih", "okul-parolasi") == 503
