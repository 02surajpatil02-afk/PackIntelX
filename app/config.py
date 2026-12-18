import os
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import load_dotenv


@dataclass(frozen=True, repr=False)
class Settings:
    db: Path
    customer_keys: dict[str, str]
    workflow_key: str
    cipher: Fernet
    webhook_url: str
    timeout: int
    openai_key: str
    model: str
    google_id: str
    google_secret: str
    redirect_uri: str

    @classmethod
    def load(cls):
        load_dotenv()
        keys = {c: os.getenv(f"CUSTOMER_{c}_KEY", "") for c in ("A", "B")}
        workflow_key = os.getenv("WORKFLOW_KEY", "")
        all_keys = [*keys.values(), workflow_key, os.getenv("TOKEN_ENCRYPTION_KEY", "")]
        if len(set(all_keys)) != 4 or any(len(k) < 32 or not k.isascii() for k in all_keys):
            raise ValueError("Set distinct private keys in .env. Use setup_local.py for a new setup.")
        return cls(
            db=Path(os.getenv("DATABASE_PATH", "data/packintelx.sqlite3")),
            customer_keys=keys,
            workflow_key=workflow_key,
            cipher=Fernet(all_keys[-1]),
            webhook_url=os.getenv(
                "N8N_WEBHOOK_URL", "http://localhost:5678/webhook/packintelx-research"
            ),
            timeout=int(os.getenv("JOB_TIMEOUT_SECONDS", "600")),
            openai_key=os.getenv("OPENAI_API_KEY", ""),
            model=os.getenv("OPENAI_MODEL", "gpt-5.4-mini"),
            google_id=os.getenv("GOOGLE_CLIENT_ID", ""),
            google_secret=os.getenv("GOOGLE_CLIENT_SECRET", ""),
            redirect_uri=os.getenv("GOOGLE_REDIRECT_URI", "http://localhost:8000/gmail/callback"),
        )
