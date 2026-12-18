import json
import secrets
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from . import db, gmail, research
from .config import Settings
from .models import AnalysisRequest, Claim, Evidence, ServiceError


def dispatch(config, client, job_id):
    try:
        response = client.post(config.webhook_url, json={"analysis_id": job_id}, timeout=10)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        db.fail(
            config.db,
            job_id,
            f"n8n webhook returned HTTP {exc.response.status_code}. Check the URL and publish the workflow.",
            "queued",
        )
    except (httpx.HTTPError, httpx.InvalidURL):
        db.fail(config.db, job_id, "Could not reach n8n. Check the service and webhook URL.", "queued")


def status_view(row):
    return {
        "analysis_id": row["id"],
        "created_at": datetime.fromtimestamp(row["created"], tz=UTC).isoformat(),
        "status": row["status"],
        "error": row["error"],
        "delivery": {
            "status": row["delivery"],
            "sender": row["sender"],
            "recipient": json.loads(row["request"])["recipient"],
            "message_id": row["message_id"],
            "error": row["delivery_error"],
        },
        "report": json.loads(row["report"]) if row["report"] else None,
        "html_path": f"/analyses/{row['id']}/report" if row["report"] else None,
    }


def create_app(config: Settings | None = None, transport=None):
    config = config or Settings.load()
    client = httpx.Client(transport=transport, follow_redirects=False, trust_env=False)

    @asynccontextmanager
    async def lifespan(app):
        db.initialize(config.db)
        with client:
            yield

    app = FastAPI(
        title="PackIntelX",
        version="1.0",
        lifespan=lifespan,
        description="Authorize with your customer key. Connect Gmail, submit a comparison, "
        "then review the report before explicitly requesting delivery.",
    )
    bearer = HTTPBearer(auto_error=False)
    internal_key = APIKeyHeader(name="X-Workflow-Key", auto_error=False)

    def customer_auth(auth: HTTPAuthorizationCredentials | None = Security(bearer)):
        supplied = auth.credentials if auth else ""
        for customer, key in config.customer_keys.items():
            if secrets.compare_digest(supplied.encode(), key.encode()):
                return customer
        raise HTTPException(
            401, "A valid customer key is required.", headers={"WWW-Authenticate": "Bearer"}
        )

    def workflow_auth(key: str | None = Security(internal_key)):
        if not key or not secrets.compare_digest(key.encode(), config.workflow_key.encode()):
            raise HTTPException(401, "Invalid workflow credential.")

    @app.middleware("http")
    async def private_response(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, error):
        # Do not echo arbitrary payloads, credential fields or sensitive query values.
        problems = [{"loc": item["loc"], "msg": item["msg"]} for item in error.errors()]
        return JSONResponse(status_code=422, content={"detail": problems})

    def owned_job(conn, job_id, customer):
        db.expire(conn)
        row = db.job_for(conn, job_id, customer)
        if not row:
            raise HTTPException(404, "Analysis not found.")
        return row

    @app.get("/health", tags=["Service"])
    def health():
        return {"status": "ok"}

    app.include_router(gmail.gmail_router(config, client, customer_auth))

    @app.post("/analyses", status_code=202, tags=["Analyses"])
    def submit(
        payload: AnalysisRequest, tasks: BackgroundTasks, customer: str = Depends(customer_auth)
    ):
        """Queue one comparison. This does not send email."""
        job_id = str(uuid4())
        now = time.time()
        with db.connect(config.db) as conn:
            account = db.account_for(conn, customer)
            if account and gmail.mailbox(account["sender"]) == gmail.mailbox(payload.recipient):
                raise HTTPException(422, "Choose a recipient different from the connected sender.")
            conn.execute(
                """
                INSERT INTO jobs (id,customer,created,deadline,request,status)
                VALUES (?,?,?,?,?,'queued')
            """,
                (job_id, customer, now, now + config.timeout, payload.model_dump_json()),
            )
        tasks.add_task(dispatch, config, client, job_id)
        return {"analysis_id": job_id, "status": "queued", "status_path": f"/analyses/{job_id}"}

    @app.get("/analyses/{analysis_id}", tags=["Analyses"])
    def status(analysis_id: UUID, customer: str = Depends(customer_auth)):
        with db.connect(config.db) as conn:
            return status_view(owned_job(conn, str(analysis_id), customer))

    @app.get("/analyses/{analysis_id}/report", response_class=HTMLResponse, tags=["Analyses"])
    def report(analysis_id: UUID, customer: str = Depends(customer_auth)):
        with db.connect(config.db) as conn:
            row = owned_job(conn, str(analysis_id), customer)
        if row["status"] != "completed":
            raise HTTPException(409, "A completed report is required.")
        return HTMLResponse(
            research.render(json.loads(row["report"])),
            headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'"
            },
        )

    async def no_overrides(request: Request):
        if await request.body() or request.query_params:
            raise HTTPException(422, "This endpoint accepts no sender, recipient or other overrides.")

    @app.post("/analyses/{analysis_id}/email", tags=["Analyses"], dependencies=[Depends(no_overrides)])
    def email(analysis_id: UUID, customer: str = Depends(customer_auth)):
        """Send the saved report from your connected Gmail to the original recipient once."""
        job_id = str(analysis_id)
        with db.connect(config.db) as conn:
            # Serialize the state check and reservation, then release the lock before calling Google.
            conn.execute("BEGIN IMMEDIATE")
            row = owned_job(conn, job_id, customer)
            if row["status"] != "completed":
                raise HTTPException(409, "A completed report is required.")
            if row["delivery"] not in {"not_requested", "failed"}:
                raise HTTPException(409, "Already sent, in progress or awaiting manual confirmation.")
            account = db.account_for(conn, customer)
            payload = AnalysisRequest.model_validate_json(row["request"])
            sender = account["sender"] if account else None
            conn.execute(
                """
                UPDATE jobs SET delivery='sending', delivery_started=?, sender=?, delivery_error=NULL
                WHERE id=? AND customer=?
            """,
                (time.time(), sender, job_id, customer),
            )

        message_id = error = None
        try:
            if not account:
                raise ServiceError("Connect Gmail before requesting delivery.")
            if gmail.mailbox(sender) == gmail.mailbox(payload.recipient):
                raise ServiceError("The recipient must differ from the connected sender.")
            html = research.render(json.loads(row["report"]))
            message_id = gmail.send_report(
                config, client, account, payload.recipient, payload.company.name, html
            )
            delivery = "sent"
        except gmail.UnknownDelivery as exc:
            delivery, error = "unknown", str(exc)
        except ServiceError as exc:
            delivery, error = "failed", str(exc)
        except Exception:
            delivery, error = "unknown", "Could not confirm sending. Check the sender's Sent folder."
        with db.connect(config.db) as conn:
            conn.execute(
                """
                UPDATE jobs SET delivery=?, delivery_error=?, message_id=? WHERE id=? AND customer=?
            """,
                (delivery, error, message_id, job_id, customer),
            )
            result = status_view(db.job_for(conn, job_id, customer))["delivery"]
        invalid_sender = not account or gmail.mailbox(sender) == gmail.mailbox(payload.recipient)
        return JSONResponse(
            result, status_code=200 if delivery == "sent" else (409 if invalid_sender else 502)
        )

    @app.post("/internal/claim", dependencies=[Depends(workflow_auth)], include_in_schema=False)
    def claim(payload: Claim):
        # n8n splits the response array into one HTTP Request item per search.
        with db.connect(config.db) as conn:
            db.expire(conn)
            row = conn.execute(
                """
                UPDATE jobs SET status='running' WHERE id=? AND status='queued' RETURNING request
            """,
                (str(payload.analysis_id),),
            ).fetchone()
        if not row:
            raise HTTPException(409, "No queued analysis with this ID.")
        return research.queries(AnalysisRequest.model_validate_json(row["request"]))

    @app.post("/internal/evidence", dependencies=[Depends(workflow_auth)], include_in_schema=False)
    def finish(payload: Evidence):
        job_id = str(payload.analysis_id)
        with db.connect(config.db) as conn:
            db.expire(conn)
            row = conn.execute(
                """
                UPDATE jobs SET processing=1 WHERE id=? AND status='running' AND processing=0
                RETURNING request
            """,
                (job_id,),
            ).fetchone()
        if not row:
            raise HTTPException(409, "Analysis is not awaiting evidence.")
        try:
            request = AnalysisRequest.model_validate_json(row["request"])
            result = research.build_report(config, client, request, payload)
            research.render(result)
        except ServiceError as exc:
            db.fail(config.db, job_id, str(exc), "running")
        except Exception:
            db.fail(config.db, job_id, "Failed to process research or render report.", "running")
        else:
            with db.connect(config.db) as conn:
                db.expire(conn)
                conn.execute(
                    """
                    UPDATE jobs SET status='completed', report=? WHERE id=? AND status='running'
                """,
                    (json.dumps(result), job_id),
                )
        with db.connect(config.db) as conn:
            return {
                "status": conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
            }

    return app
