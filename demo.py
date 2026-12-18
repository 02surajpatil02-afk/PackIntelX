"""Run from a private terminal. Only Python's standard library is needed."""

import argparse
import json
import time
from getpass import getpass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID

ROOT = Path(__file__).resolve().parent
API = "http://localhost:8000"


def main():
    parser = argparse.ArgumentParser(description="Submit a demo or retrieve an existing report.")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument(
        "--sample", choices=["A", "B"], help="Example input only. Your key controls access."
    )
    selection.add_argument("--id", type=UUID, help="Resume an existing analysis under your key.")
    parser.add_argument(
        "--send", action="store_true", help="Ask for confirmation to email the existing report."
    )
    args = parser.parse_args()
    if args.send and not args.id:
        parser.error("Review the report first, then run with --id and --send.")
    key = getpass("Customer API key (hidden): ").strip()

    def call(path, method="GET", body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = Request(
            API + path,
            data=data,
            method=method,
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=90) as response:
                if response.headers.get_content_type() == "text/html":
                    return response.read()
                return json.load(response)
        except HTTPError as exc:
            detail = json.load(exc)
            raise SystemExit(
                f"HTTP {exc.code} — {detail.get('detail') or detail.get('error')}"
            ) from None
        except (URLError, TimeoutError):
            raise SystemExit(
                "API unavailable. Check Docker and the analysis status before retrying."
            ) from None

    account = call("/gmail")
    print("Connected sender", account["sender"] or "(none)")
    if args.sample:
        body = json.loads((ROOT / "examples" / f"customer-{args.sample.lower()}.json").read_text())
        print(
            "Comparing",
            body["company"]["name"],
            "with",
            ", ".join(c["name"] for c in body["competitors"]),
        )
        body["recipient"] = input("Separate, authorized test recipient: ").strip()
        job_id = UUID(call("/analyses", "POST", body)["analysis_id"])
    else:
        job_id = args.id
    print("Analysis ID", job_id)
    path = f"/analyses/{job_id}"
    previous = None
    while True:
        result = call(path)
        if result["status"] != previous:
            print("Analysis", result["status"])
            previous = result["status"]
        if previous == "failed":
            raise SystemExit(result["error"])
        if previous == "completed":
            break
        time.sleep(3)
    delivery = result["delivery"]
    print("Email", delivery["status"], delivery["error"] or "")
    output = ROOT / "data"
    output.mkdir(exist_ok=True)
    (output / f"{job_id}.json").write_text(json.dumps(result["report"], indent=2), encoding="utf-8")
    report = output / f"{job_id}.html"
    report.write_bytes(call(path + "/report"))
    print("Open", report)
    if args.send:
        if not account["connected"]:
            raise SystemExit(f"Connect at {API}/gmail/link first.")
        if delivery["status"] not in ("not_requested", "failed"):
            raise SystemExit("Delivery already attempted. Check the original sender's Sent folder.")
        print("From", account["sender"], "to", delivery["recipient"])
        if input("Type SEND to send this report: ").strip() == "SEND":
            print("Email", call(path + "/email", "POST"))
    elif delivery["status"] in ("not_requested", "failed"):
        print(f"After review, use python demo.py --id {job_id} --send to request email.")


if __name__ == "__main__":
    main()
