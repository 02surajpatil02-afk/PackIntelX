import io
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from email.message import Message

import httpx
import pytest
from fastapi.testclient import TestClient

import demo
from app import db, research
from app.main import create_app

from .fakes import (
    WORKFLOW,
    Providers,
    consent,
    customer,
    model_answer,
    sample,
    search_result,
    settings,
    start_consent,
)


@pytest.fixture
def service(tmp_path):
    config = settings(tmp_path / "test.sqlite")
    providers = Providers()
    with TestClient(create_app(config, httpx.MockTransport(providers))) as api:
        yield api, providers, config


def submit(api, who="A", body=None):
    response = api.post("/analyses", json=body or sample(who), headers=customer(who))
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "queued"
    return response.json()["status_path"]


def status(api, path, who="A"):
    response = api.get(path, headers=customer(who))
    assert response.status_code == 200
    return response.json()


def test_profile_citations_are_scoped_to_the_available_evidence():
    sources = {
        "S1": {"subject": "company"},
        "S2": {"subject": "company"},
        "S3": {"subject": "competitor_1"},
    }
    schema = research.comparison_schema(sources)
    recommendations = schema["properties"]["recommendations"]
    assert recommendations["minItems"] == recommendations["maxItems"] == 3
    definitions = schema["$defs"]
    overall = definitions["Insight"]["properties"]["sources"]
    assert overall["minItems"] == 1
    assert overall["items"]["enum"] == ["S1", "S2", "S3"]
    for slot, ids in [("company", ["S1", "S2"]), ("competitor_1", ["S3"])]:
        fields = schema["properties"][slot]["properties"]
        for field, item in fields.items():
            ref, empty = item["anyOf"]
            assert empty == {"type": "null"}
            props = definitions[ref["$ref"].split("/")[-1]]["properties"]
            if field in research.DIMENSIONS:
                assert props["source_id"]["enum"] == ids
            else:
                assert props["sources"]["items"]["enum"] == ids
    missing = schema["properties"]["competitor_2"]["properties"]
    assert all(item == {"type": "null"} for item in missing.values())


def claim(api, path):
    payload = {"analysis_id": path.split("/")[-1]}
    response = api.post("/internal/claim", json=payload, headers=WORKFLOW)
    assert response.status_code == 200
    assert len(response.json()) == 6
    assert api.post("/internal/claim", json=payload, headers=WORKFLOW).status_code == 409
    searches = [
        {"index": item["index"], "failed": False, "results": search_result(item["search"])["results"]}
        for item in response.json()
    ]
    return {**payload, "searches": searches}


def finish(api, evidence, expected="completed"):
    response = api.post("/internal/evidence", json=evidence, headers=WORKFLOW)
    assert response.status_code == 200, response.text
    assert response.json() == {"status": expected}
    assert api.post("/internal/evidence", json=evidence, headers=WORKFLOW).status_code == 409


def test_two_customers_interleaved(service):
    api, providers, config = service
    jobs = {}
    for who in "AB":
        assert consent(api, who).status_code == 303
        address = f"sender{who.lower()}@gmail.com"
        assert api.get("/gmail", headers=customer(who)).json() == {"connected": True, "sender": address}
        with db.connect(config.db) as conn:
            encrypted = db.account_for(conn, who)["encrypted_token"]
            assert b"refresh-" not in encrypted
        path = jobs[who] = submit(api, who)
        assert status(api, path, who)["status"] == "queued"
        assert api.post(path + "/email", headers=customer(who)).status_code == 409

    assert providers.hooks == [{"analysis_id": path.split("/")[-1]} for path in jobs.values()]
    evidence = {who: claim(api, path) for who, path in jobs.items()}
    for who in "BA":
        path = jobs[who]
        assert status(api, path, who)["status"] == "running"
        finish(api, evidence[who])
        result = status(api, path, who)
        assert result["status"] == "completed"
        assert len(result["report"]["profiles"]) == 3
        assert result["delivery"]["status"] == "not_requested"
        assert "refresh-" not in json.dumps(result)
        assert sample(who)["recipient"] not in json.dumps(providers.model_inputs)
        html = api.get(result["html_path"], headers=customer(who)).text
        assert "Unavailable" in html and "Evidence comparison" in html
        assert all(s["url"] in html for s in result["report"]["sources"].values())
        other = customer("A" if who == "B" else "B")
        assert api.get(path, headers=other).status_code == 404
        assert api.get(path + "/report", headers=other).status_code == 404
        assert api.post(path + "/email", headers=other).status_code == 404
        url = path + "/email"
        assert api.post(url, headers=customer(who), json={"sender": "x@x.com"}).status_code == 422
        assert api.post(url, headers=customer(who)).json()["status"] == "sent"
        assert api.post(url, headers=customer(who)).status_code == 409
        auth, message = providers.messages[-1]
        assert auth == f"Bearer access-{who}"
        assert message["From"] == f"sender{who.lower()}@gmail.com"
        assert message["To"] == sample(who)["recipient"]
        assert sample(who)["company"]["name"] in message["Subject"]
        assert sample(who)["company"]["name"] in message.get_body(("html",)).get_content()
    assert len(providers.messages) == 2


def test_no_customer_or_internal_impersonation(service):
    api, providers, _ = service
    assert api.post("/analyses", json=sample("A"), headers=WORKFLOW).status_code == 401
    assert api.get("/gmail").status_code == 401
    link = api.get("/gmail/link")
    assert link.status_code == 200 and 'type="password"' in link.text
    assert "mock-A" not in link.text and "mock-B" not in link.text
    assert link.headers["cache-control"] == "no-store"
    assert api.post("/gmail/connect", headers=customer("invalid")).status_code == 401
    body = dict(sample("A"), customer_id="B", sender="private-value")
    response = api.post("/analyses", json=body, headers=customer("A"))
    assert response.status_code == 422 and "private-value" not in response.text
    path = submit(api)
    assert (
        api.post("/internal/claim", json=providers.hooks[0], headers=customer("A")).status_code == 401
    )
    evidence = claim(api, path)
    assert api.post("/internal/evidence", json=evidence).status_code == 401
    evidence["searches"][0]["index"] = 1
    assert api.post("/internal/evidence", json=evidence, headers=WORKFLOW).status_code == 422


@pytest.mark.parametrize(
    "update",
    [
        {"competitors": sample("A")["competitors"][:1]},
        {"competitors": sample("A")["competitors"] * 2},
        {"competitors": sample("A")["competitors"][:1] * 2},
        {"company": {"name": "A"}},
        {"company": {"name": "A", "website": "http://127.0.0.1"}},
        {"company": {"name": "A", "website": "https://user:password@example.com"}},
        {"recipient": "broken"},
        {"recipient": "test@a.com\r\nBcc: x@x.com"},
        {"recipient": "test@a.com,x@x.com"},
    ],
)
def test_invalid_request(service, update):
    api, providers, _ = service
    response = api.post("/analyses", json={**sample("A"), **update}, headers=customer("A"))
    assert response.status_code == 422
    assert not providers.hooks


def test_browser_binding_state_replay_and_account_reuse(service):
    api, _, _ = service
    state = start_consent(api, "A")
    original = api.cookies.get("packintelx_oauth")
    api.cookies.clear()
    params = {"state": state, "code": "A"}
    assert api.get("/gmail/callback", params=params).status_code == 400
    api.cookies.set("packintelx_oauth", original, path="/gmail/callback")
    assert api.get("/gmail/callback", params=params, follow_redirects=False).status_code == 303
    assert api.get("/gmail/callback", params=params).status_code == 400
    assert consent(api, "B", "A").status_code == 409
    assert api.get("/gmail", headers=customer("B")).json()["connected"] is False


def test_recipient_checked_at_submit_and_send(service):
    api, providers, _ = service
    body = dict(sample("A"), recipient="s.endera+tag@googlemail.com")
    path = submit(api, body=body)
    finish(api, claim(api, path))
    assert consent(api, "A").status_code == 303
    assert api.post("/analyses", json=body, headers=customer("A")).status_code == 422
    assert api.post(path + "/email", headers=customer("A")).json()["status"] == "failed"
    assert not providers.messages


@pytest.mark.parametrize(("code", "expected"), [(403, "failed"), (500, "unknown"), (0, "unknown")])
def test_mail_failure_preserves_completed_report(service, code, expected):
    api, providers, _ = service
    path = submit(api)
    finish(api, claim(api, path))
    url = path + "/email"
    assert api.post(url, headers=customer("A")).status_code == 409
    assert status(api, path)["delivery"]["status"] == "failed"
    assert consent(api, "A").status_code == 303
    providers.mail_status = code
    assert api.post(url, headers=customer("A")).status_code == 502
    row = status(api, path)
    assert row["status"] == "completed" and row["report"]
    assert row["delivery"]["status"] == expected
    assert row["delivery"]["message_id"] is None
    providers.mail_status = 200
    assert api.post(url, headers=customer("A")).status_code == (200 if expected == "failed" else 409)


def test_concurrent_delivery_is_serialized(service):
    api, providers, _ = service
    consent(api, "A")
    path = submit(api)
    finish(api, claim(api, path))
    with ThreadPoolExecutor(max_workers=3) as pool:
        sends = list(pool.map(lambda _: api.post(path + "/email", headers=customer("A")), range(3)))
    assert sorted(r.status_code for r in sends) == [200, 409, 409]
    assert len(providers.messages) == 1


def test_failed_hook_and_timeout(service):
    api, providers, config = service
    providers.webhook_status = 404
    assert "404" in status(api, submit(api))["error"]
    providers.webhook_status = 200
    path = submit(api)
    evidence = claim(api, path)
    with db.connect(config.db) as conn:
        conn.execute("UPDATE jobs SET deadline=0")
    assert api.post("/internal/evidence", json=evidence, headers=WORKFLOW).status_code == 409
    assert status(api, path)["status"] == "failed"


@pytest.mark.parametrize("stage", ["tavily", "llm", "citation"])
def test_generation_failures(service, stage):
    api, providers, _ = service
    path = submit(api)
    evidence = claim(api, path)
    if stage == "tavily":
        for item in evidence["searches"]:
            item.update(failed=True, results=[])
    elif stage == "llm":
        providers.model_status = 429
    else:
        providers.model = lambda data: {
            **model_answer(data),
            "threats": {"text": "Oops", "sources": ["S99"]},
        }
    finish(api, evidence, "failed")
    row = status(api, path)
    assert row["error"] and not row["report"]
    assert row["delivery"]["status"] == "not_requested"


def test_quote_check_partial_data_and_escaping(service):
    api, providers, _ = service
    payload = dict(
        sample("A"), company={"name": "<script>alert(1)</script>", "description": "A platform"}
    )
    path = submit(api, body=payload)
    evidence = claim(api, path)
    evidence["searches"][2]["results"][0]["url"] = "https://clickup.com.example.org/trick"
    evidence["searches"][3]["failed"] = True

    def hallucinate(data):
        answer = model_answer(data)
        answer["company"]["pricing"] = {"quote": "Invented price", "source_id": "S1"}
        answer["company"]["audience"] = {"quote": "Fixture", "source_id": "S3"}
        return answer

    providers.model = hallucinate
    finish(api, evidence)
    report = status(api, path)["report"]
    assert report["warnings"] and len(report["sources"]) == 4
    assert all(report["profiles"][0][field] is None for field in ["audience", "pricing"])
    html = api.get(path + "/report", headers=customer("A")).text
    assert "<script>" not in html and "Invented price" not in html and "trick" not in html


def test_demo_download_and_explicit_confirmation(service, monkeypatch, tmp_path, capsys):
    api, providers, _ = service
    assert consent(api, "A").status_code == 303

    def local_request(request, timeout):
        assert timeout > 0
        response = api.request(
            request.method, request.selector, headers=dict(request.header_items()), content=request.data
        )
        assert response.is_success, response.text
        if request.selector == "/analyses":
            finish(api, claim(api, response.json()["status_path"]))
        stream = io.BytesIO(response.content)
        stream.headers = Message()
        stream.headers["Content-Type"] = response.headers["content-type"]
        return stream

    (tmp_path / "examples").mkdir()
    (tmp_path / "examples" / "customer-a.json").write_text(json.dumps(sample("A")))
    prompts = iter(["reader@example.com", "cancel", "SEND"])
    monkeypatch.setattr(demo, "ROOT", tmp_path)
    monkeypatch.setattr(demo, "getpass", lambda _: "mock-A")
    monkeypatch.setattr(demo, "urlopen", local_request)
    monkeypatch.setattr("builtins.input", lambda _: next(prompts))
    monkeypatch.setattr(sys, "argv", ["demo.py", "--sample", "A"])
    demo.main()
    job_id = providers.hooks[0]["analysis_id"]
    assert (tmp_path / "data" / f"{job_id}.html").is_file()
    assert (tmp_path / "data" / f"{job_id}.json").is_file()
    assert not providers.messages
    monkeypatch.setattr(sys, "argv", ["demo.py", "--id", job_id, "--send"])
    demo.main()
    assert not providers.messages
    demo.main()
    assert providers.messages[0][1]["To"] == "reader@example.com"
    assert "mock-A" not in capsys.readouterr().out
