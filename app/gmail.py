"""Google OAuth and Gmail. Only this module handles plaintext Google tokens."""

import base64
import hashlib
import secrets
import sqlite3
import time
from email.message import EmailMessage
from email.policy import SMTP
from pathlib import Path
from urllib.parse import urlencode

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import EmailStr, TypeAdapter

from .db import account_for, connect
from .models import ServiceError

SCOPE = "https://www.googleapis.com/auth/gmail.send"
TOKEN_URL = "https://oauth2.googleapis.com/token"
INFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


class UnknownDelivery(ServiceError):
    """Gmail may have accepted the message already. Do not automatically retry."""


def mailbox(address: str) -> str:
    user, domain = address.casefold().split("@")
    if domain in {"gmail.com", "googlemail.com"}:
        return user.split("+")[0].replace(".", "") + "@gmail.com"
    return address.casefold()


def digest(value: str):
    return hashlib.sha256(value.encode()).hexdigest()


def challenge(verifier: str):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def google_token(client, config, **fields):
    response = client.post(
        TOKEN_URL,
        data={"client_id": config.google_id, "client_secret": config.google_secret, **fields},
        timeout=15,
    )
    response.raise_for_status()
    return response.json()


def gmail_router(config, client, authenticate):
    router = APIRouter(prefix="/gmail", tags=["Gmail"])

    @router.get("/link", response_class=HTMLResponse, include_in_schema=False)
    def link_page():
        return HTMLResponse(
            Path(__file__).with_name("link.html").read_text(encoding="utf-8"),
            headers={
                "Content-Security-Policy": "default-src 'none'; connect-src 'self'; "
                "style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
            },
        )

    @router.get("")
    def gmail_status(customer: str = Depends(authenticate)):
        with connect(config.db) as db:
            row = account_for(db, customer)
        return {"connected": bool(row), "sender": row["sender"] if row else None}

    @router.post("/connect")
    def start(response: Response, customer: str = Depends(authenticate)):
        """Open the returned consent URL in this same browser within ten minutes."""
        if not config.google_id or not config.google_secret:
            raise HTTPException(503, "Configure Google OAuth credentials first.")
        state, browser, verifier = (secrets.token_urlsafe(48) for _ in range(3))
        with connect(config.db) as db:
            db.execute("DELETE FROM oauth WHERE expires <= ? OR customer=?", (time.time(), customer))
            db.execute(
                "INSERT INTO oauth VALUES (?,?,?,?,?)",
                (digest(state), digest(browser), customer, verifier, time.time() + 600),
            )
        response.set_cookie(
            "packintelx_oauth",
            browser,
            max_age=600,
            httponly=True,
            secure=config.redirect_uri.startswith("https:"),
            samesite="lax",
            path="/gmail/callback",
        )
        params = {
            "client_id": config.google_id,
            "redirect_uri": config.redirect_uri,
            "response_type": "code",
            "scope": f"openid email {SCOPE}",
            "access_type": "offline",
            "prompt": "select_account consent",
            "state": state,
            "code_challenge": challenge(verifier),
            "code_challenge_method": "S256",
        }
        return {
            "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)
        }

    @router.get("/callback", include_in_schema=False)
    def callback(request: Request, state: str = "", code: str = ""):
        browser = request.cookies.get("packintelx_oauth", "")
        with connect(config.db) as db:
            pending = db.execute(
                "DELETE FROM oauth WHERE state_hash=? AND browser_hash=? AND expires>? RETURNING *",
                (digest(state), digest(browser), time.time()),
            ).fetchone()
        if not pending or not code:
            raise HTTPException(400, "Consent denied, expired or in another browser. Start again.")
        try:
            tokens = google_token(
                client,
                config,
                code=code,
                code_verifier=pending["verifier"],
                redirect_uri=config.redirect_uri,
                grant_type="authorization_code",
            )
            if SCOPE not in tokens.get("scope", "").split() or not tokens.get("refresh_token"):
                raise HTTPException(400, "Allow Gmail send access and offline access, then reconnect.")
            identity = client.get(
                INFO_URL, headers={"Authorization": "Bearer " + tokens["access_token"]}, timeout=15
            )
            identity.raise_for_status()
            user = identity.json()
            if user.get("email_verified") is not True or not user.get("sub"):
                raise HTTPException(400, "Google did not verify this account.")
            sender = TypeAdapter(EmailStr).validate_python(user["email"])
            encrypted = config.cipher.encrypt(tokens["refresh_token"].encode())
            with connect(config.db) as db:
                db.execute(
                    """
                    INSERT INTO gmail VALUES (?,?,?,?)
                    ON CONFLICT(customer) DO UPDATE SET google_sub=excluded.google_sub,
                        sender=excluded.sender, encrypted_token=excluded.encrypted_token
                """,
                    (pending["customer"], user["sub"], sender, encrypted),
                )
        except sqlite3.IntegrityError:
            raise HTTPException(
                409, "This Google account is already connected to another customer."
            ) from None
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            raise HTTPException(
                502, "Google authorization failed. Check OAuth settings and reconnect."
            ) from None
        redirect = RedirectResponse("/gmail/connected", status_code=303)
        redirect.delete_cookie("packintelx_oauth", path="/gmail/callback")
        return redirect

    @router.get("/connected", include_in_schema=False)
    def connected():
        return {"message": "Gmail connected. Return to /docs and check GET /gmail."}

    return router


def send_report(config, client, account, recipient, company, html):
    try:
        refresh = config.cipher.decrypt(account["encrypted_token"]).decode()
        token = google_token(client, config, refresh_token=refresh, grant_type="refresh_token")[
            "access_token"
        ]
        info = client.get(INFO_URL, headers={"Authorization": "Bearer " + token}, timeout=15)
        info.raise_for_status()
        identity = info.json()
        if (
            identity["sub"] != account["google_sub"]
            or identity["email_verified"] is not True
            or identity["email"].casefold() != account["sender"].casefold()
        ):
            raise ServiceError("Connected Google identity changed. Reconnect Gmail.")
    except (InvalidToken, httpx.HTTPError, KeyError, TypeError, ValueError):
        raise ServiceError("Could not authorize Gmail. Reconnect the sender and retry.") from None

    message = EmailMessage(policy=SMTP)
    message["From"] = account["sender"]
    message["To"] = recipient
    message["Subject"] = f"Competitive analysis for {company}"
    message.set_content("Open the HTML version of this email for the full report and sources.")
    message.add_alternative(html, subtype="html")
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
    try:
        response = client.post(
            SEND_URL, headers={"Authorization": "Bearer " + token}, json={"raw": raw}, timeout=30
        )
        if 400 <= response.status_code < 500:
            raise ServiceError(
                f"Gmail rejected this email (HTTP {response.status_code}). Check permissions and quota."
            )
        response.raise_for_status()
        message_id = response.json()["id"]
        if not message_id or not isinstance(message_id, str):
            raise ValueError
        return message_id
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        raise UnknownDelivery(
            "Gmail acceptance unconfirmed. Check the sender's Sent folder before resending."
        ) from None
