"""Generate local secrets without printing them or overwriting an existing setup."""

import base64
import secrets
from pathlib import Path


def main():
    folder = Path(__file__).resolve().parent
    settings = (folder / ".env.example").read_text(encoding="utf-8")
    for name in ("CUSTOMER_A_KEY", "CUSTOMER_B_KEY", "WORKFLOW_KEY", "TOKEN_ENCRYPTION_KEY"):
        key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
        settings = settings.replace(f"{name}=\n", f"{name}={key}\n")
    try:
        with (folder / ".env").open("x", encoding="utf-8") as handle:
            handle.write(settings)
    except FileExistsError:
        raise SystemExit(
            "Existing .env left unchanged. See .env.example for required fields."
        ) from None
    print("Created .env. Add your OpenAI and Google settings locally. Keep this file private.")


if __name__ == "__main__":
    main()
