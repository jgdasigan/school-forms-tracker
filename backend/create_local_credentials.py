import os
from argparse import ArgumentParser
from pathlib import Path
from secrets import token_urlsafe

from dotenv import dotenv_values, set_key

PASSWORD_KEY = "RAPID_REGISTRAR_PASSWORD"


def repair_password(env_file: Path) -> None:
    password = dotenv_values(env_file).get(PASSWORD_KEY) or ""
    if 12 <= len(password) <= 128:
        print(f"{PASSWORD_KEY} in backend/.env already meets the length requirement; no settings changed.")
        return

    set_key(env_file, PASSWORD_KEY, token_urlsafe(24), quote_mode="never")
    print(f"Generated a new {PASSWORD_KEY} in backend/.env. Existing accounts were not changed.")


def main() -> None:
    parser = ArgumentParser(description="Set up local administrator credentials.")
    parser.add_argument(
        "--repair-password",
        action="store_true",
        help="Replace a missing or invalid-length bootstrap password in the local .env.",
    )
    args = parser.parse_args()
    env_file = Path(__file__).with_name(".env")
    try:
        # Exclusive creation keeps an existing login and its settings intact.
        descriptor = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if args.repair_password:
            repair_password(env_file)
        else:
            print("backend/.env already exists; no settings changed.")
        return

    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(
            "RAPID_REGISTRAR_EMAIL=rapid-demo@example.com\n"
            f"{PASSWORD_KEY}={token_urlsafe(24)}\n"
            'RAPID_REGISTRAR_NAME="Jovelyn Dasigan"\n'
        )
    print("Created backend/.env with local administrator credentials.")


if __name__ == "__main__":
    main()
