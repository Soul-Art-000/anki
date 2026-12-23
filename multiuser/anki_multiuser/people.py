# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Imports classes and people that were exported from another system.

The file looks like this. No passwords are read; teachers and admins hand them out.

    {
      "source": "okul",
      "people": [
        {"id": "ogrenci:1", "name": "Ad Soyad", "role": "student",
         "classes": ["5. Sınıf"]},
        {"id": "ogretmen:1", "name": "Ad Soyad", "role": "teacher",
         "username": "ad.soyad", "classes": ["5. Sınıf", "6. Sınıf"]}
      ]
    }

Importing again updates names and classes, and adds new people. Accounts that are
no longer in the file are only counted, as their cards should not be lost.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .accounts import AccountError, Accounts, username_from_name


@dataclass
class ImportResult:
    created: int = 0
    updated: int = 0
    missing: int = 0


def import_people(accounts: Accounts, data: dict[str, Any]) -> ImportResult:
    source = str(data["source"])
    people = data["people"]
    for person in people:
        # an admin is only ever made on the server
        if person["role"] not in ("student", "teacher"):
            raise AccountError(f"Geçersiz görev: {person['role']!r}")

    result = ImportResult()
    classes = {c.name: c.id for c in accounts.classes()}
    users = accounts.list_users()
    taken = {user.username.lower() for user in users}
    seen = set()
    for person in people:
        external_id = f"{source}:{person['id']}"
        name = " ".join(str(person["name"]).split())
        seen.add(external_id)
        user = accounts.user_by_external_id(external_id)
        if user is None:
            base = username = person.get("username") or username_from_name(name)
            number = 2
            while username.lower() in taken:
                username = f"{base}{number}"
                number += 1
            user = accounts.create_user(
                username,
                None,
                role=person["role"],
                full_name=name,
                external_id=external_id,
            )
            taken.add(username.lower())
            result.created += 1
        else:
            accounts.set_full_name(user.id, name)
            username = person.get("username")
            if username and username != user.username:
                accounts.set_username(user.id, username)
            result.updated += 1
        class_ids = []
        for class_name in person["classes"]:
            if class_name not in classes:
                classes[class_name] = accounts.create_class(class_name).id
            class_ids.append(classes[class_name])
        accounts.set_classes(user.id, class_ids)

    known = accounts.external_ids(source)
    result.missing = len(known - seen)
    return result
