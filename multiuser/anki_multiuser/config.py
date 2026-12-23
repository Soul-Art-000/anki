# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path


def _default_assets() -> Path:
    """Anki's prebuilt JS/CSS: from ANKI_MU_ASSETS, or the installed aqt wheel."""
    if path := os.environ.get("ANKI_MU_ASSETS"):
        return Path(path)
    import _aqt

    return Path(next(iter(_aqt.__path__))) / "data" / "web"


@dataclass
class Config:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8090
    # Send the session cookie over HTTPS only. Enable when behind a TLS proxy.
    secure_cookies: bool = False
    # Address of a reverse proxy whose X-Forwarded-* headers may be trusted.
    trusted_proxy: str | None = None
    app_name: str = "Anki Çok Kullanıcılı"
    source_url: str = "https://github.com/Soul-Art-000/anki/tree/feat/cok-kullanicili"
    # Accounts whose external id has this prefix sign in with the password of the
    # system that they came from; see external_login.py.
    external_login_socket: str = ""
    external_login_prefix: str = ""
    external_login_name: str = ""
    # Lets anyone who can reach the server open a student's account by picking a name.
    student_picker: bool = False
    max_upload_mb: int = 250
    max_media_mb: int = 20
    session_days: int = 14
    idle_close_secs: int = 600
    assets_dir: Path = field(default_factory=_default_assets)

    @staticmethod
    def from_env() -> Config:
        env = os.environ.get
        config = Config(
            data_dir=Path(env("ANKI_MU_DATA", "data")).resolve(),
            host=env("ANKI_MU_HOST", "127.0.0.1"),
            port=int(env("ANKI_MU_PORT", "8090")),
            secure_cookies=env("ANKI_MU_SECURE_COOKIES", "0") == "1",
            trusted_proxy=env("ANKI_MU_TRUSTED_PROXY") or None,
            max_upload_mb=int(env("ANKI_MU_MAX_UPLOAD_MB", "250")),
        )
        config.external_login_socket = env("ANKI_MU_EXTERNAL_LOGIN_SOCKET", "")
        config.external_login_prefix = env("ANKI_MU_EXTERNAL_LOGIN_PREFIX", "")
        config.external_login_name = env("ANKI_MU_EXTERNAL_LOGIN_NAME", "")
        config.student_picker = env("ANKI_MU_STUDENT_PICKER", "0") == "1"
        config.app_name = env("ANKI_MU_APP_NAME", config.app_name)
        config.source_url = env("ANKI_MU_SOURCE_URL", config.source_url)
        return config

    def prepare(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def secret_key(self) -> bytes:
        "Key that signs media links; created on first use."
        path = self.data_dir / "secret.key"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return path.read_bytes()
        key = secrets.token_bytes(32)
        with os.fdopen(fd, "wb") as file:
            file.write(key)
        return key
