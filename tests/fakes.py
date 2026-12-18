"""No external calls. The Docker smoke test allows only its local n8n webhook."""

import base64
import json
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
from cryptography.fernet import Fernet

from app import gmail, research
from app.config import Settings

ROOT = Path(__file__).resolve().parents[1]


def sample(who):
    return json.loads((ROOT / "examples" / f"customer-{who.lower()}.json").read_text())


def settings(db):
    return Settings(
        db=db,
        customer_keys={"A": "mock-A", "B": "mock-B"},
        workflow_key="mock-workflow",
        cipher=Fernet(Fernet.generate_key()),
        webhook_url="http://n8n:5678/webhook/packintelx-research",
        timeout=600,
        openai_key="mock-model",
        model="mock",
        google_id="mock-google",
        google_secret="mock-secret",
        redirect_uri="http://localhost:8000/gmail/callback",
    )


def customer(who):
    return {"Authorization": f"Bearer mock-{who}"}


WORKFLOW = {"X-Workflow-Key": "mock-workflow"}


def search_result(search):
    host = search.get("include_domains", ["example.com"])[0]
    topic = "pricing" if "pricing plans" in search["query"] else "features"
    return {
        "query": search["query"],
        "results": [
            {"url": f"https://{host}/{topic}", "content": f"Fixture {topic} excerpt for {host}."}
        ],
    }


def model_answer(data):
    sources = data["evidence"]
    insight = {"sources": list(sources), "text": "Simulated strategic interpretation."}
    answer = {key: insight for key in ["executive_summary", *research.SECTIONS]}
    answer["recommendations"] = [insight] * 3
    for slot in research.SUBJECTS:
        related = [ref for ref, source in sources.items() if source["subject"] == slot]
        profile = dict.fromkeys([*research.PROFILE_FIELDS, *research.DIMENSIONS])
        if related:
            ref = related[0]
            profile["features"] = {"source_id": ref, "quote": sources[ref]["excerpt"]}
            for field in research.PROFILE_FIELDS:
                profile[field] = {"text": f"Simulated {field}.", "sources": [ref]}
        answer[slot] = profile
    return answer


class Providers:
    def __init__(self, real_workflow=False):
        self.real_workflow = real_workflow
        self.hooks = []
        self.messages = []
        self.model_inputs = []
        self.webhook_status = 200
        self.model_status = 200
        self.mail_status = 200
        self.model = model_answer

    def __call__(self, request):
        url = str(request.url)
        if request.url.host == "n8n":
            self.hooks.append(json.loads(request.content))
            if self.real_workflow:
                return httpx.post(
                    url,
                    content=request.content,
                    headers={"Content-Type": "application/json"},
                    timeout=10,
                    trust_env=False,
                )
            return httpx.Response(self.webhook_status)
        if url == research.OPENAI_URL:
            args = json.loads(request.content)
            assert args["text"]["format"]["strict"] is True
            data = json.loads(args["input"])
            self.model_inputs.append(data)
            output = self.model(data)
            part = {"type": "output_text", "text": json.dumps(output)}
            return httpx.Response(
                self.model_status,
                json={"status": "completed", "output": [{"type": "message", "content": [part]}]},
            )
        if url == gmail.TOKEN_URL:
            fields = parse_qs(request.content.decode())
            if fields["grant_type"] == ["authorization_code"]:
                who = fields["code"][0]
                assert len(fields["code_verifier"][0]) >= 43
                return httpx.Response(
                    200,
                    json={
                        "scope": gmail.SCOPE,
                        "access_token": "access-" + who,
                        "refresh_token": "refresh-" + who,
                    },
                )
            who = fields["refresh_token"][0].removeprefix("refresh-")
            return httpx.Response(200, json={"access_token": "access-" + who})
        if url == gmail.INFO_URL:
            who = request.headers["authorization"].removeprefix("Bearer access-")
            return httpx.Response(
                200,
                json={
                    "email_verified": True,
                    "sub": "google-" + who,
                    "email": f"sender{who.lower()}@gmail.com",
                },
            )
        if url == gmail.SEND_URL:
            raw = base64.urlsafe_b64decode(json.loads(request.content)["raw"])
            mail = BytesParser(policy=policy.default).parsebytes(raw)
            self.messages.append((request.headers["authorization"], mail))
            if self.mail_status == 0:
                raise httpx.ReadTimeout("Mock timeout")
            return httpx.Response(self.mail_status, json={"id": "fixture-" + str(len(self.messages))})
        raise AssertionError("Unexpected provider request")


def start_consent(api, who):
    response = api.post("/gmail/connect", headers=customer(who))
    assert response.status_code == 200
    params = parse_qs(urlparse(response.json()["authorization_url"]).query)
    assert params["code_challenge_method"] == ["S256"]
    return params["state"][0]


def consent(api, who, google_user=None):
    state = start_consent(api, who)
    return api.get(
        "/gmail/callback", params={"code": google_user or who, "state": state}, follow_redirects=False
    )
