# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import argparse
import getpass
import json
import logging
import signal
import sys
from pathlib import Path
from types import FrameType

from .accounts import AccountError, Accounts
from .config import Config


def _create_admin(config: Config, username: str) -> int:
    accounts = Accounts(config.data_dir / "accounts.db")
    password = getpass.getpass("Parola: ")
    if password != getpass.getpass("Parola (yeniden): "):
        print("Parolalar aynı değil.", file=sys.stderr)
        return 1
    try:
        accounts.create_user(username, password, role="admin")
    except AccountError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Yönetici hesabı açıldı: {username}")
    return 0


def _import_people(config: Config, file: Path) -> int:
    from .people import import_people

    accounts = Accounts(config.data_dir / "accounts.db")
    try:
        result = import_people(accounts, json.loads(file.read_text("utf8")))
    except (AccountError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(
        f"{result.created} hesap açıldı, {result.updated} hesap güncellendi, "
        f"{result.missing} hesap artık kaynakta yok (değiştirilmedi)."
    )
    return 0


def _serve(config: Config) -> int:
    import waitress  # type: ignore[import-untyped]

    from .app import create_app

    app = create_app(config)
    pool = app.extensions["anki_collections"]
    pool.start_idle_closer()

    def on_terminate(_signum: int, _frame: FrameType | None) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, on_terminate)
    proxy_args = (
        {
            "trusted_proxy": config.trusted_proxy,
            "trusted_proxy_count": 1,
            "trusted_proxy_headers": {"x-forwarded-for", "x-forwarded-proto"},
        }
        if config.trusted_proxy
        else {}
    )
    print(f"Sunucu hazır: http://{config.host}:{config.port}", flush=True)
    try:
        waitress.serve(
            app,
            host=config.host,
            port=config.port,
            threads=16,
            clear_untrusted_proxy_headers=True,
            max_request_body_size=(config.max_upload_mb + 1) * 1024 * 1024,
            **proxy_args,
        )
    finally:
        pool.shutdown()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="anki-multiuser")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="sunucuyu başlat")
    create = commands.add_parser("create-admin", help="yönetici hesabı aç")
    create.add_argument("username")
    people = commands.add_parser(
        "import-people", help="sınıfları ve kişileri JSON dosyasından al"
    )
    people.add_argument("file", type=Path)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    config = Config.from_env()
    config.prepare()
    if args.command == "create-admin":
        return _create_admin(config, args.username)
    if args.command == "import-people":
        return _import_people(config, args.file)
    return _serve(config)


if __name__ == "__main__":
    sys.exit(main())
