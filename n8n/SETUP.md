# Set up the shared n8n workflow

Use this checklist for the supplied Docker Compose stack. Both customers use **one published workflow**. The only two credentials in n8n are a callback header for FastAPI and a Tavily search header.

## 1. Open the workflow

1. Start Docker Desktop. In the project directory run `docker compose up -d --build` after setting up [the local environment](../README.md#1-start-the-project).
2. Open [localhost:5678](http://localhost:5678). If the owner setup page appears, create your private local owner account. This login is for managing n8n. Neither Gmail sender needs an n8n account.
3. In **Workflows**, open **PackIntelX - Competitive research** if it is already listed. Otherwise create a blank workflow, open the top-right **…** menu and choose **Import from File** or **Import JSON**. Select [competitive-analysis.json](competitive-analysis.json). Import the file only once. See [n8n's import guide](https://docs.n8n.io/workflows/export-import/).
4. Check for the five connected nodes below. The HTTP Request nodes need credentials before publishing.

```text
Receive job → Claim research → Search Tavily → Group six searches → Submit evidence
```

## 2. Configure the two Header Auth credentials

In each HTTP Request node, **Authentication** should be **Generic Credential Type** with **Generic Auth Type** set to **Header Auth**. Use the credential picker to create or select a saved credential. The credential display name and the HTTP header name are different fields.

| Open this node | Credential display name | Header Name | Header Value |
|---|---|---|---|
| Claim research | PackIntelX API | `X-Workflow-Key` | Copy the entire value of `WORKFLOW_KEY` from your local `.env`, including any trailing `=`. No prefix. |
| Search Tavily | Tavily Search | `Authorization` | Type `Bearer` followed by one space and your private [Tavily API key](https://app.tavily.com/). |
| Submit evidence | PackIntelX API | `X-Workflow-Key` | Select the credential you already created for **Claim research**. |

Save each credential. If the dialog offers domain restrictions, allow `api` for the API credential and `api.tavily.com` for the search credential. Keep the existing node methods, expressions and URLs. The header format for search is in the [Tavily Search API reference](https://docs.tavily.com/documentation/api-reference/endpoint/search).

Keep keys out of node bodies, code, pinned data and manually entered HTTP headers. Store them only in **Credentials**. OpenAI and Gmail are handled by Python. Adding Gmail nodes or selecting a fixed sender would bypass the per-customer delivery logic.

## 3. Check the nodes and publish

| Node | Expected setup | What happens |
|---|---|---|
| Receive job | Webhook, POST, `packintelx-research`, respond immediately | Receives a random analysis ID. Only an existing queued job can start. |
| Claim research | POST `http://api:8000/internal/claim` | FastAPI atomically claims the job, changes it to `running` and returns six search items. |
| Search Tavily | POST `https://api.tavily.com/search` | One item per request, with a delay between requests. A failed search is retained as a missing result. |
| Group six searches | Aggregate all items into `responses` | Combines the results in the order the searches were issued. |
| Submit evidence | POST `http://api:8000/internal/evidence` | Sends the ID and six sanitized result groups. FastAPI checks evidence, calls the model and stores the outcome. |

1. Save the workflow and select **Publish**. If prompted for a version name, use any descriptive name. Publish again after editing node settings. See [n8n's publishing guide](https://docs.n8n.io/workflows/publish/).
2. The [Webhook node](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.webhook/) must use the production path `/webhook/packintelx-research`. The host browser shows `localhost:5678`. Inside Compose, Python uses `n8n:5678` and n8n reaches Python at `api:8000`. Leave these service names in place.
3. Submit a request through Python using [the two-customer walkthrough](../README.md#4-run-the-two-customer-demo). The webhook accepts a stored job ID. An invented ID or a replay will fail at **Claim research**. The **Listen for test event** button registers a temporary test path and is unnecessary here.
4. Check the API's `status` and `delivery` fields. The n8n webhook acknowledges the request before the report exists. Even a successful n8n HTTP callback can return `{"status":"failed"}` if research or model validation failed.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Webhook HTTP 404 | Publish the workflow and confirm the POST production path. A second workflow cannot share the same method and path. |
| Job stays queued | Check **Claim research**, its credential and the `api` hostname. A bad workflow key causes HTTP 401. |
| Job stays running | Check the aggregate destination, callback credential and **Submit evidence** URL. With the default timeout, the next status read after ten minutes marks it failed. |
| No usable evidence | Check Tavily's header prefix, quota and the submitted domains. Empty search coverage is possible. |
| A model error appears after research | Set `OPENAI_API_KEY`, verify model access and recreate the API container using `docker compose up -d --force-recreate api`. |
| n8n mentions a missing Python task runner | This workflow uses only built-in Webhook, HTTP Request and Aggregate nodes. The Python service runs in a separate container. |
| You already use n8n Cloud | The supplied hostnames are private Docker names. Use this local stack for the demonstration. A hosted integration would require separate reachable HTTPS endpoints and webhook authentication. |

The sample stack listens on loopback. Keep the editor and webhook private. Execution payload retention is disabled. To troubleshoot, start with the API status and use synthetic data for any manual execution. Keep the original credential-free workflow file for sharing.
