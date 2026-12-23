# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from anki_multiuser.accounts import (
    AccountError,
    Accounts,
    short_names,
    sort_people,
    username_from_name,
)
from anki_multiuser.app import create_app
from anki_multiuser.config import Config
from anki_multiuser.people import import_people
from flask import Flask
from flask.testing import FlaskClient
from test_server import PASSWORD, app, sign_in, upload

from anki.collection import (
    Collection,
    DeckIdLimit,
    ExportAnkiPackageOptions,
)
from anki.decks import DeckId

__all__ = ["app"]


@pytest.fixture
def school(app: Flask) -> dict[str, int]:
    """Ali is in 5, Ayşe in 6. The teacher only has 5."""
    accounts: Accounts = app.extensions["anki_accounts"]
    teacher = accounts.create_user("ogretmen", PASSWORD, role="teacher")
    ids = {user.username: user.id for user in accounts.list_users()}
    for name in ("ali", "ayse"):
        accounts.update_user(ids[name], role="student")
    five, six = accounts.create_class("5. Sınıf"), accounts.create_class("6. Sınıf")
    accounts.set_classes(teacher.id, [five.id])
    accounts.set_classes(ids["ali"], [five.id])
    accounts.set_classes(ids["ayse"], [six.id])
    return ids | {"5": five.id, "6": six.id}


@pytest.fixture
def apkg(tmp_path: Path) -> bytes:
    col = Collection(str(tmp_path / "kaynak.anki2"))
    deck = col.decks.id("Kesirler")
    assert deck
    notetype = col.models.by_name("Basic") or col.models.all()[0]
    for number in range(3):
        note = col.new_note(notetype)
        note.fields[0] = f"soru {number}"
        note.fields[1] = f"cevap {number}"
        col.add_note(note, DeckId(deck))
    path = tmp_path / "deste.apkg"
    col.export_anki_package(
        out_path=str(path),
        options=ExportAnkiPackageOptions(
            with_scheduling=False,
            with_deck_configs=False,
            with_media=True,
            legacy=False,
        ),
        limit=DeckIdLimit(DeckId(deck)),
    )
    col.close()
    return path.read_bytes()


def hand_out(client: FlaskClient, data: bytes, class_id: int) -> Any:
    return upload(client, "/api/packages", "deste.apkg", data, class_id=str(class_id))


def deck_names(client: FlaskClient) -> list[str]:
    return [deck["name"] for deck in client.get("/api/decks").json["decks"]]


def add_reviews(app: Flask, user_id: int, reviews: list[tuple[int, int, int]]) -> None:
    "Adds (ease, milliseconds, days ago) for the user's first card."
    with app.extensions["anki_collections"].use(user_id) as col:
        card_id = col.db.scalar("select min(id) from cards")
        now = int(time.time() * 1000)
        for index, (ease, millis, days_ago) in enumerate(reviews):
            col.db.execute(
                "insert into revlog values (?, ?, -1, ?, 1, 1, 2500, ?, 1)",
                now - days_ago * 86_400_000 - index,
                card_id,
                ease,
                millis,
            )


# Handing out decks
##########################################################################


def test_deck_reaches_only_the_chosen_class(
    app: Flask, school: dict[str, int], apkg: bytes
) -> None:
    response = hand_out(sign_in(app, "ogretmen"), apkg, school["5"])

    assert response.json == {"cards": 3}
    assert "Kesirler" in deck_names(sign_in(app, "ali"))
    assert "Kesirler" not in deck_names(sign_in(app, "ayse"))


def test_student_who_joins_later_gets_the_deck_once(
    app: Flask, school: dict[str, int], apkg: bytes
) -> None:
    hand_out(sign_in(app, "ogretmen"), apkg, school["5"])
    app.extensions["anki_accounts"].set_classes(school["ayse"], [school["5"]])
    ayse = sign_in(app, "ayse")

    assert "Kesirler" in deck_names(ayse)
    deck_id = next(
        d["id"] for d in ayse.get("/api/decks").json["decks"] if d["name"] == "Kesirler"
    )
    ayse.delete(f"/api/decks/{deck_id}", json={})
    assert "Kesirler" not in deck_names(ayse), "a deleted deck must not come back"


def test_stopping_a_package_keeps_cards(
    app: Flask, school: dict[str, int], apkg: bytes, tmp_path: Path
) -> None:
    teacher, ali = sign_in(app, "ogretmen"), sign_in(app, "ali")
    hand_out(teacher, apkg, school["5"])
    assert "Kesirler" in deck_names(ali)
    url = f"/api/classes/{school['5']}"
    package = teacher.get(url).json["packages"][0]
    assert package["delivered"] == 1

    assert teacher.delete(f"{url}/packages/{package['id']}", json={}).status_code == 200

    assert teacher.get(url).json["packages"] == []
    assert "Kesirler" in deck_names(ali)
    assert list((tmp_path / "packages").iterdir()) == []


def test_broken_package_is_refused(app: Flask, school: dict[str, int]) -> None:
    teacher = sign_in(app, "ogretmen")
    assert hand_out(teacher, b"bozuk", school["5"]).status_code == 400
    assert teacher.get(f"/api/classes/{school['5']}").json["packages"] == []


# Permissions
##########################################################################


def test_teacher_is_limited_to_own_classes(
    app: Flask, school: dict[str, int], apkg: bytes
) -> None:
    teacher = sign_in(app, "ogretmen")
    other = f"/api/classes/{school['6']}"
    assert [c["name"] for c in teacher.get("/api/classes").json["classes"]] == [
        "5. Sınıf"
    ]
    assert teacher.get(other).status_code == 403
    assert teacher.post(f"{other}/login-cards", json={}).status_code == 403
    assert hand_out(teacher, apkg, school["6"]).status_code == 403
    assert teacher.get("/api/users").status_code == 403
    body = {"password": "yeni-parola"}
    assert (
        teacher.post(f"/api/users/{school['ali']}/password", json=body).status_code
        == 200
    )
    for other_user in ("ayse", "mudur"):
        url = f"/api/users/{school[other_user]}/password"
        assert teacher.post(url, json=body).status_code == 403


def test_student_sees_no_class_data(
    app: Flask, school: dict[str, int], apkg: bytes
) -> None:
    ali = sign_in(app, "ali")
    url = f"/api/classes/{school['5']}"
    assert ali.get("/api/classes").json["classes"] == []
    assert ali.get(url).status_code == 403
    assert ali.post(f"{url}/login-cards", json={}).status_code == 403
    assert ali.post("/api/classes", json={"name": "x"}).status_code == 403
    assert hand_out(ali, apkg, school["5"]).status_code == 403
    reset = f"/api/users/{school['ayse']}/password"
    assert ali.post(reset, json={"password": "yeni-parola"}).status_code == 403


def test_student_cannot_make_cards(
    app: Flask, school: dict[str, int], apkg: bytes
) -> None:
    hand_out(sign_in(app, "ogretmen"), apkg, school["5"])
    ali = sign_in(app, "ali")
    deck_names(ali)
    info = ali.get("/api/notetypes").json
    before = ali.get("/api/cards").json
    note_id = before["cards"][0]["note_id"]
    note = {
        "notetype_id": info["notetypes"][0]["id"],
        "deck_id": info["default_deck"],
        "fields": ["a", "b"],
        "tags": [],
    }

    refused = [
        ali.post("/api/notes", json=note),
        ali.put(f"/api/notes/{note_id}", json={"fields": ["a", "b"], "tags": []}),
        ali.post("/api/decks", json={"name": "Benim"}),
        upload(ali, "/api/import", "deste.apkg", apkg),
        upload(ali, "/api/import", "kart.csv", b"a,b", deck_id=info["default_deck"]),
        upload(ali, "/api/media", "a.png", b"x"),
    ]

    assert [r.status_code for r in refused] == [403] * 6
    assert ali.get("/api/cards").json == before


# Analysis
##########################################################################


def test_report_counts_studying_in_the_period(
    app: Flask, school: dict[str, int], apkg: bytes
) -> None:
    teacher = sign_in(app, "ogretmen")
    hand_out(teacher, apkg, school["5"])
    deck_names(sign_in(app, "ali"))
    # the third answer was a break of 10 minutes, and only counts as one
    add_reviews(
        app,
        school["ali"],
        [(3, 60_000, 0), (1, 60_000, 0), (3, 600_000, 2), (4, 60_000, 20)],
    )

    def report(days: int) -> dict[str, Any]:
        return teacher.get(f"/api/classes/{school['5']}?days={days}").json

    week = report(7)
    [ali] = week["students"]
    assert (ali["reviews"], ali["minutes"], ali["active_days"]) == (3, 3, 2)
    assert ali["recall"] == 67
    assert ali["history"][-1] == 2
    assert ali["history"][-3] == 1
    assert report(1)["students"][0]["reviews"] == 2
    assert report(0)["students"][0]["reviews"] == 4
    assert week["hardest"] == [
        {"text": "soru 0", "answers": 3, "lapses": 1, "students": 1}
    ]


def test_private_cards_are_counted_but_not_shown(
    app: Flask, school: dict[str, int]
) -> None:
    # a card from when the account still belonged to a teacher
    with app.extensions["anki_collections"].use(school["ali"]) as col:
        note = col.new_note(col.models.all()[0])
        note.fields[0] = "özel soru"
        note.fields[1] = "özel cevap"
        col.add_note(note, DeckId(1))
    add_reviews(app, school["ali"], [(1, 5_000, 0)])

    response = sign_in(app, "ogretmen").get(f"/api/classes/{school['5']}")

    assert response.json["students"][0]["reviews"] == 1
    assert response.json["hardest"] == []
    assert "özel" not in response.get_data(as_text=True)
    assert "\\u00f6zel" not in response.get_data(as_text=True)


# People
##########################################################################

PEOPLE = {
    "source": "okul",
    "people": [
        {
            "id": "o:1",
            "name": "Işıl  Çınar",
            "role": "student",
            "classes": ["5. Sınıf"],
        },
        {
            "id": "o:2",
            "name": "Işıl Naz Çınar",
            "role": "student",
            "classes": ["7. Sınıf"],
        },
        {
            "id": "t:1",
            "name": "Ömer Usta",
            "role": "teacher",
            "username": "omer",
            "classes": ["5. Sınıf", "7. Sınıf"],
        },
    ],
}


def test_import_people_can_be_repeated(tmp_path: Path) -> None:
    accounts = Accounts(tmp_path / "accounts.db")
    assert import_people(accounts, PEOPLE).created == 3
    people = {u.username: u for u in accounts.list_users()}
    assert set(people) == {"isil.cinar", "isil.cinar2", "omer"}
    assert people["isil.cinar"].full_name == "Işıl Çınar"
    assert not any(u.has_password for u in people.values())

    moved = [{**PEOPLE["people"][0], "classes": ["6. Sınıf"]}]  # type: ignore[dict-item]
    result = import_people(accounts, {"source": "okul", "people": moved})

    assert (result.created, result.updated, result.missing) == (0, 1, 2)
    [school_class] = accounts.classes(people["isil.cinar"].id)
    assert school_class.name == "6. Sınıf"


def test_import_cannot_make_admins(tmp_path: Path) -> None:
    accounts = Accounts(tmp_path / "accounts.db")
    person = {"id": "1", "name": "Kötü Niyet", "role": "admin", "classes": []}
    with pytest.raises(AccountError):
        import_people(accounts, {"source": "okul", "people": [person]})
    assert accounts.list_users() == []


def test_account_without_password_cannot_sign_in(app: Flask) -> None:
    app.extensions["anki_accounts"].create_user("yeni", None)
    for password in ("", "yeni", PASSWORD):
        response = app.test_client().post(
            "/api/login", json={"username": "yeni", "password": password}
        )
        assert response.status_code in (400, 401)


def test_login_cards_only_for_those_without_password(app: Flask) -> None:
    accounts: Accounts = app.extensions["anki_accounts"]
    school_class = accounts.create_class("7. Sınıf")
    student = accounts.create_user("yeni", None, full_name="Yeni Talebe")
    accounts.set_classes(student.id, [school_class.id])
    admin = sign_in(app, "mudur")
    url = f"/api/classes/{school_class.id}/login-cards"

    [card] = admin.post(url, json={}).json["cards"]

    signed_in = sign_in(app, "yeni", card["password"])
    assert signed_in.get("/api/session").json["user"]["must_change_password"]
    assert admin.post(url, json={}).json["cards"] == []


def test_turkish_names() -> None:
    assert username_from_name("Ayşe Gül Çınar") == "ayse.cinar"
    assert username_from_name("İrem ŞIK") == "irem.sik"


def test_people_are_sorted_in_turkish(tmp_path: Path) -> None:
    accounts = Accounts(tmp_path / "accounts.db")
    names = ["Zeki", "Çağla", "Cem", "İrem", "Irmak", "Deniz"]
    for index, name in enumerate(names):
        accounts.create_user(f"kisi{index}", None, full_name=name)
    assert [u.full_name for u in sort_people(accounts.list_users())] == [
        "Cem",
        "Çağla",
        "Deniz",
        "Irmak",
        "İrem",
        "Zeki",
    ]


# Signing in by picking a name
##########################################################################


@pytest.fixture
def picker(tmp_path: Path) -> Iterator[tuple[Flask, dict[str, int]]]:
    app = create_app(Config(data_dir=tmp_path / "secmeli", student_picker=True))
    accounts: Accounts = app.extensions["anki_accounts"]
    accounts.create_user("mudur", PASSWORD, role="admin")
    five = accounts.create_class("5. Sınıf")
    ids = {}
    for username, name, role in (
        ("ali.yilmaz", "Ali Yılmaz", "student"),
        ("ogretmen", "Salih Usta", "teacher"),
        ("kapali", "Kapalı Hesap", "student"),
    ):
        user = accounts.create_user(username, None, role=role, full_name=name)
        accounts.set_classes(user.id, [five.id])
        ids[username] = user.id
    accounts.update_user(ids["kapali"], active=False)
    ids["sinifsiz"] = accounts.create_user("sinifsiz", None).id
    yield app, ids
    app.extensions["anki_collections"].shutdown()


def pick(client: FlaskClient, user_id: int) -> int:
    return client.post("/api/student-login", json={"id": user_id}).status_code


def test_student_signs_in_by_name(picker: tuple[Flask, dict[str, int]]) -> None:
    app, ids = picker
    client = app.test_client()
    response = client.get("/api/students")
    assert response.json["classes"] == [
        {
            "name": "5. Sınıf",
            "students": [{"id": ids["ali.yilmaz"], "name": "Ali Y."}],
        }
    ]

    assert pick(client, ids["ali.yilmaz"]) == 200

    assert client.get("/api/decks").status_code == 200
    session = client.get("/api/session")
    assert session.json["user"]["full_name"] == "Ali Y."
    assert "lmaz" not in session.get_data(as_text=True), "the surname must not leak"


def test_only_active_students_can_be_picked(
    picker: tuple[Flask, dict[str, int]],
) -> None:
    app, ids = picker
    for name in ("ogretmen", "kapali", "sinifsiz"):
        client = app.test_client()
        assert pick(client, ids[name]) == 403
        assert client.get("/api/decks").status_code == 401
    assert pick(app.test_client(), 999) == 403


def test_picked_account_cannot_lose_anything(
    picker: tuple[Flask, dict[str, int]],
) -> None:
    app, ids = picker
    client = app.test_client()
    pick(client, ids["ali.yilmaz"])
    refused = [
        client.delete("/api/decks/1", json={}),
        client.patch("/api/decks/1", json={"name": "x"}),
        client.delete("/api/notes/1", json={}),
        client.post(
            "/_anki/updateDeckConfigs",
            data=b"",
            headers={"Content-Type": "application/binary"},
        ),
        client.post("/api/password", json={"current": "", "new": "yeni-parola"}),
    ]
    assert [r.status_code for r in refused] == [403] * 5


def test_names_are_not_listed_unless_enabled(
    app: Flask, school: dict[str, int]
) -> None:
    client = app.test_client()
    assert client.get("/api/students").status_code == 404
    assert pick(client, school["ali"]) == 404


def test_short_names_stay_different() -> None:
    assert short_names(["Ali Yılmaz", "Ali Yıldız", "Işıl Naz Koç", "Emir"]) == [
        "Ali Yılm.",
        "Ali Yıld.",
        "Işıl Naz K.",
        "Emir",
    ]
    assert short_names([]) == []
