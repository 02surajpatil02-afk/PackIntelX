# PackIntelX

Submit a company and two competitors to FastAPI, gather public evidence in one reusable n8n workflow, review a cited HTML and JSON comparison, then request delivery from the customer's connected Gmail account.

**Start here** · [n8n setup](n8n/SETUP.md) · [Workflow JSON](n8n/competitive-analysis.json) · [Implementation notes](IMPLEMENTATION.md) · [Local API docs](http://localhost:8000/docs)

| To do this | Use |
|---|---|
| Try the complete workflow with simulated providers, no keys and no emails | [Run the isolated test](#test-without-provider-keys) |
| Configure the local demonstration | Docker Desktop, Python 3.11+, a Tavily key, an OpenAI API key and a Google OAuth web client |
| Demonstrate customer isolation | Two different Google test accounts plus separate recipient inboxes you control or have permission to use |

## 1. Start the project

Open PowerShell in the directory containing `compose.yaml`. On a **fresh checkout**, generate private values once.

```powershell
python setup_local.py
```

If `.env` exists, keep it. The setup script never overwrites it. Open the private file locally and set `OPENAI_API_KEY`. You can add the Google settings in step 3. The default model is [GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini). Use an account with API access and quota. Live runs can incur charges. Each analysis attempts six basic searches and one model request when evidence is available.

```powershell
docker compose up -d --build
docker compose ps
Invoke-RestMethod http://localhost:8000/health
```

The API is at [localhost:8000/docs](http://localhost:8000/docs) and n8n at [localhost:5678](http://localhost:5678). SQLite tables are created on startup. Compose persists jobs and account connections in the `analyses` volume and n8n settings, workflows and credentials in `n8n_data`. Use `docker compose stop` to stop the demo and `docker compose start` to resume it. Preserve the volumes and the encryption key.

## 2. Configure n8n

Follow the [node-by-node setup](n8n/SETUP.md). Open **PackIntelX - Competitive research** in Workflows. If missing, import [the JSON](n8n/competitive-analysis.json). Create two **Header Auth** credentials.

| Nodes | Header | Value to enter privately |
|---|---|---|
| Claim research and Submit evidence | `X-Workflow-Key` | `WORKFLOW_KEY` from `.env` |
| Search Tavily | `Authorization` | `Bearer`, a space and your [Tavily key](https://app.tavily.com/) |

Save and **Publish**. Keep the production path `/webhook/packintelx-research`. All customers share this workflow. Only Python manages Gmail.

## 3. Connect the two Gmail accounts

1. Open [Google Cloud Console](https://console.cloud.google.com/), select a project and enable the [Gmail API](https://console.cloud.google.com/apis/library/gmail.googleapis.com).
2. In **Google Auth Platform**, set up **Branding** and **Audience**. For a local external test app keep it in **Testing** and add both Gmail senders as test users. In **Data Access**, allow `openid`, `https://www.googleapis.com/auth/userinfo.email` and `https://www.googleapis.com/auth/gmail.send`. See [Google's consent setup](https://developers.google.com/workspace/guides/configure-oauth-consent).
3. Under **Clients**, create a **Web application** OAuth client. Add the exact authorized redirect URI `http://localhost:8000/gmail/callback`. Use `localhost` throughout the browser flow, including the connection page.
4. Fill in `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in your private `.env`. After editing that file, run the following to load the new values.

   ```powershell
   docker compose up -d --force-recreate api
   ```

5. Visit [Connect Gmail](http://localhost:8000/gmail/link), paste the **value** of `CUSTOMER_A_KEY` and choose Gmail A on Google's consent screen. Grant send access. Return to the same page and repeat with `CUSTOMER_B_KEY` and Gmail B. Complete one connection before starting the next one. Use the Google account you intend to send from.
6. Check `GET /gmail` with each customer key, or check the connected sender printed by the demo. Revisit the link to reauthorize. With Gmail scopes, external apps in Testing typically receive [refresh tokens that expire after seven days](https://developers.google.com/identity/protocols/oauth2#expiration). Organization policy and user revocation can also restrict access.

The app can generate reports before Gmail is connected. It requires the customer's own connection to deliver a report. No Gmail password is entered into PackIntelX or n8n.

## 4. Run the two-customer demo

Use a private terminal. The demo prompts for a hidden customer key and a separate authorized recipient. **A and B choose sample input files only**. The API derives identity exclusively from the key.

```powershell
python demo.py --sample A
python demo.py --sample B
```

- Use Customer A's key for [Asana vs ClickUp and monday.com](examples/customer-a.json). Use Customer B's key for [Freshdesk vs Zendesk and Help Scout](examples/customer-b.json).
- Note the analysis IDs. The script polls status and saves `data/<id>.json` and `data/<id>.html`. Open each HTML file and check the facts, links, recommendations and any research warnings.
- To demonstrate isolation, run `python demo.py --id <B-ID>` and enter A's key. Expect HTTP 404. The email endpoint applies the same ownership check.
- To demonstrate a failure without sending, submit a recipient identical to the connected sender. Expect HTTP 422. The isolated test also shows the analysis reaching `failed` after search errors. For a separate delivery failure, the API tests simulate Gmail HTTP 403 and verify the report remains `completed`.
- For a **real send**, replace the ID in the command below. Use the matching customer key, verify From and To, then type `SEND`. Repeat for the other ID. This is the only demo command that can send email.

```powershell
python demo.py --id <analysis-id> --send
```

Keep the message IDs and check both Gmail Sent folders and the test recipient inboxes. A provider message ID indicates acceptance. Verify actual arrival separately. Do not record credential entry, OAuth URLs, developer tools, Swagger's generated authorization headers or private files.

## API reference and example

The [interactive API](http://localhost:8000/docs) accepts the raw customer key through **Authorize**. For an HTTP client use `Authorization: Bearer <customer-key>`. Keep keys out of URLs. The request schema accepts exactly two competitors with websites, one company with a website or description, optional priorities and one recipient.

| Method and path | Result |
|---|---|
| `GET /health` | Public readiness check |
| `GET /gmail/link` | Browser page to begin linking a sender |
| `POST /gmail/connect` | Starts OAuth with a browser-bound state and returns a Google authorization URL |
| `GET /gmail` | Current customer's connection state and verified sender |
| `POST /analyses` | HTTP 202, analysis ID and status path |
| `GET /analyses/{id}` | Queue status, error, structured report, HTML path and separate delivery state |
| `GET /analyses/{id}/report` | Authenticated HTML after completion |
| `POST /analyses/{id}/email` | Explicit delivery. Supply no body or query parameters. |

An example `POST /analyses` body follows. Replace the placeholder address with an authorized test inbox before using it.

```json
{
  "company": {"name": "Asana", "website": "https://asana.com"},
  "competitors": [
    {"name": "ClickUp", "website": "https://clickup.com"},
    {"name": "monday.com", "website": "https://monday.com"}
  ],
  "priorities": ["Team pricing", "Project automation", "Target customers"],
  "recipient": "manager-a@example.com"
}
```

A successful submission returns the following shape.

```json
{
  "analysis_id": "99285a55-d647-4fb5-8efb-eea3d8961a05",
  "status": "queued",
  "status_path": "/analyses/99285a55-d647-4fb5-8efb-eea3d8961a05"
}
```

Analysis states are `queued`, `running`, `completed` and `failed`. Email has its own `delivery.status` and `delivery.error`. Retry a definite failure after correcting the connection. For `unknown`, inspect Gmail Sent before taking further action. Duplicate or ambiguous sends are blocked.

## Environment reference

| Variable | Purpose |
|---|---|
| `CUSTOMER_A_KEY`, `CUSTOMER_B_KEY` | Separate random bearer keys. Give each customer only their own value. |
| `WORKFLOW_KEY` | Private shared credential used only by the two n8n callbacks |
| `TOKEN_ENCRYPTION_KEY` | Fernet key for Google refresh tokens. Preserve it with the database. |
| `OPENAI_API_KEY`, `OPENAI_MODEL` | Server-side access to a Responses API model with Structured Outputs |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` | Google web client and callback |
| `JOB_TIMEOUT_SECONDS` | Deadline for job completion, default 600 seconds |
| `DATABASE_PATH`, `N8N_WEBHOOK_URL` | Local Python settings. Compose overrides these with the volume path and internal n8n URL. |

Use [.env.example](.env.example) for names and nonsecret defaults. Configure the Tavily key only in n8n. Never commit `.env`, database files, exported credentials, generated reports or personal Google client JSON. Use [the included workflow](n8n/competitive-analysis.json) when sharing.

## Test without provider keys

This test uses real FastAPI and n8n containers and simulated Tavily, OpenAI, Google OAuth and Gmail responses. It imports a temporary copy of the workflow, points only its search URL at a fixture and supplies test credentials on an isolated Docker network. It exposes no ports and sends no real email. Docker needs network access to download images and dependencies on the first build.

```powershell
docker compose -f tests/compose.yaml up --build --force-recreate --abort-on-container-exit --exit-code-from check
docker compose -f tests/compose.yaml down
```

Expect two **MOCK ONLY** lines, a pass for the two-customer comparison and a pass for the HTTP 429 failure. n8n may report that its external registry is unreachable on the isolated network. Use the `check` container result as the test outcome.

For the Python tests on Windows, use a virtual environment.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check app tests demo.py setup_local.py
```

The [implementation notes](IMPLEMENTATION.md) cover architecture, research coverage, citation validation, account separation, provider limitations and failure recovery.
