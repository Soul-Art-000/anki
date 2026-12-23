# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Checks passwords of accounts that belong to another system.

A helper listens on a Unix socket. It gets one line of JSON,
`{"id": "...", "password": "..."}`, where the id is the part of the account's external
id after the configured prefix, and answers with `1` or `0`. This way the server never
sees the other system's data, and passwords changed there apply here at once.
"""

from __future__ import annotations

import json
import socket


class ExternalLoginError(Exception):
    "The helper couldn't be asked; the password may have been right."


class ExternalLogin:
    def __init__(self, socket_path: str, prefix: str, name: str) -> None:
        self._socket_path = socket_path
        self._prefix = prefix
        self.name = name

    def handles(self, external_id: str | None) -> bool:
        return bool(external_id and external_id.startswith(self._prefix))

    def verify(self, external_id: str, password: str) -> bool:
        message = {"id": external_id.removeprefix(self._prefix), "password": password}
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(10)
                sock.connect(self._socket_path)
                sock.sendall(json.dumps(message).encode() + b"\n")
                answer = sock.makefile("rb").readline(16).strip()
        except OSError as exc:
            raise ExternalLoginError(str(exc)) from exc
        if answer not in (b"0", b"1"):
            raise ExternalLoginError(f"unexpected answer: {answer!r}")
        return answer == b"1"
