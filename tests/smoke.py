"""Run the actual published workflow against local stand-ins in a private Docker network."""

import time
from pathlib import Path

import httpx
from fastapi import Header, HTTPException

from app.main import create_app

from .fakes import Providers, consent, customer, sample, search_result, settings

providers = Providers(real_workflow=True)
app = create_app(settings(Path("/tmp/test.sqlite")), transport=httpx.MockTransport(providers))


@app.post("/mock-search")
def mock_search(body: dict, authorization: str = Header()):
    if authorization != "Bearer mock-search":
        raise HTTPException(401)
    if body["query"].startswith("Failure "):
        raise HTTPException(429)
    return search_result(body)


@app.get("/test-mail")
def test_mail():
    return [
        {"from": str(message["From"]), "to": str(message["To"]), "subject": str(message["Subject"])}
        for _, message in providers.messages
    ]


def run():
    with httpx.Client(base_url="http://api:8000", trust_env=False) as api:
        for _ in range(150):
            try:
                if (
                    api.get("http://n8n:5678/healthz/readiness").is_success
                    and api.get("/health").is_success
                ):
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("Timed out waiting for test n8n and api.")
        time.sleep(3)

        jobs = {}
        for who in "AB":
            assert consent(api, who).status_code == 303
            response = api.post("/analyses", headers=customer(who), json=sample(who))
            jobs[who] = response.raise_for_status().json()["status_path"]
        assert api.get(jobs["B"], headers=customer("A")).status_code == 404
        for who, path in jobs.items():
            for _ in range(60):
                result = api.get(path, headers=customer(who)).raise_for_status().json()
                if result["status"] in {"completed", "failed"}:
                    break
                time.sleep(1)
            assert result["status"] == "completed", (result["status"], result["error"])
            assert len(result["report"]["sources"]) == 6
            assert result["report"]["profiles"][0]["name"] == sample(who)["company"]["name"]
            sent = api.post(path + "/email", headers=customer(who)).raise_for_status().json()
            assert sent["status"] == "sent"

        mail = api.get("/test-mail").json()
        assert len(mail) == 2
        for who, item in zip("AB", mail, strict=True):
            assert item["from"] == f"sender{who.lower()}@gmail.com"
            assert item["to"] == sample(who)["recipient"]
            assert sample(who)["company"]["name"] in item["subject"]
            print("MOCK ONLY", who, item)
        print("PASS: real n8n, two isolated analyses, six searches each and two simulated sends.")
        body = sample("A")
        for index, item in enumerate([body["company"], *body["competitors"]]):
            item["name"] = f"Failure {index}"
        path = (
            api.post("/analyses", headers=customer("A"), json=body)
            .raise_for_status()
            .json()["status_path"]
        )
        for _ in range(60):
            result = api.get(path, headers=customer("A")).raise_for_status().json()
            if result["status"] in {"completed", "failed"}:
                break
            time.sleep(1)
        assert result["status"] == "failed" and "Tavily" in result["error"], result["status"]
        assert result["delivery"]["status"] == "not_requested"
        print("PASS: six mock HTTP 429 responses reached the failure path. No delivery requested.")


if __name__ == "__main__":
    run()
