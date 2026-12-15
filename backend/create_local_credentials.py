import os
from pathlib import Path
from secrets import token_urlsafe


def main() -> None:
    env_file = Path(__file__).with_name(".env")
    try:
        # Exclusive creation keeps an existing login and its settings intact.
        descriptor = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        print("backend/.env already exists; no settings changed.")
        return

    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(
            "RAPID_REGISTRAR_EMAIL=rapid-demo@example.com\n"
            f"RAPID_REGISTRAR_PASSWORD={token_urlsafe(24)}\n"
            'RAPID_REGISTRAR_NAME="Jovelyn Dasigan"\n'
        )
    print("Created backend/.env with local administrator credentials.")


if __name__ == "__main__":
    main()
