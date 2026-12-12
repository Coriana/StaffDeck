# StaffDeck public API v1

Use the public API to run digital employees from a business application. Chat, API requests and scheduled tasks share the Harness v3 runtime.

## Endpoints

| Environment | Base URL | Swagger | OpenAPI |
| --- | --- | --- | --- |
| Test | `http://39.102.210.77:10087/api/v1` | `/docs` | `/openapi.json` |
| 10086 | `http://39.102.210.77:10086/api/v1` | `/docs` | `/openapi.json` |

Start integrations on the test endpoint at port 10087. `$BASE` below includes the full `/api/v1` path.

## Authentication

Include these headers in business requests:

```http
Authorization: Bearer sd_live_xxx
Content-Type: application/json
```

Omit `tenant_id` from the request body. StaffDeck derives the tenant, API client, scopes and employee access from the credential.

### Account key

Open the user menu in the upper-right corner to manage your account API key. Only you can create, rotate or disable your key. Even administrators cannot generate keys on behalf of other users.

An account key can browse the gallery, select employees, create employees and run any employee the account can access. It also lets the account manage authorized SOPs, knowledge bases, skills, tools and scheduled tasks. StaffDeck recalculates permissions on every request:

- Administrators can access and manage all visible employees in the tenant.
- Members can access employees they created, the overall employee and employees published to the gallery. They can edit only their own employees.
- Changes to roles, ownership, publication and visibility apply on the next request.

The key cannot cross tenant boundaries, exceed console permissions, reveal provider keys, tool credentials or private model reasoning, create keys for other accounts, or retrieve tenant-wide audits or usage.

### Employee runtime key

Choose **API Key** on an employee card to create a key restricted to that employee. It can create sessions, run tasks and read execution traces and artifacts. It cannot inspect complete resource configurations or run other employees.

The plaintext key appears only at creation or rotation. StaffDeck stores a recognizable prefix and a digest computed with a server-side pepper.

### Create an API client from a server

Bootstrap the client with a tenant administrator JWT:

```bash
curl -X POST "$BASE/api-clients" \
  -H "Authorization: Bearer $ADMIN_JWT" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "ERP integration",
    "scopes": ["credentials:write", "agents:*", "sessions:*", "runs:*"]
  }'
```

Now create a tenant or employee credential:

```bash
curl -X POST "$BASE/api-clients/$CLIENT_ID/credentials" \
  -H "Authorization: Bearer $ADMIN_JWT" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "finance employee runtime",
    "agent_id": "agent_xxx",
    "scopes": ["agents:read", "capabilities:read", "sessions:read", "sessions:write", "runs:create", "runs:read", "runs:cancel"]
  }'
```

Omit `agent_id` for a tenant credential, or supply it to limit access to one employee. Credential scopes must be a subset of the API client scopes.

## Run an employee

### 1. Create a persistent session

```bash
curl -X POST "$BASE/agents/$AGENT_ID/sessions" \
  -H "Authorization: Bearer $STAFFDECK_API_KEY" \
  -H "Idempotency-Key: crm-session-10001" \
  -H "Content-Type: application/json" \
  -d '{
    "external_session_id": "crm-session-10001",
    "external_user_id": "customer-9001",
    "title": "Travel reimbursement",
    "metadata": {"channel": "crm"}
  }'
```

Save the returned `id` as `$SESSION_ID`. Repeating an `external_session_id` with the same credential returns the original session.

### 2. Start a run

For chat, create a persistent run and receive server-sent events (SSE) in the same response. Events cover intent, task frames, capability calls and incremental output. Save the `X-Run-ID` response header to cancel, resume or retrieve the final result:

```bash
curl -N -X POST "$BASE/agents/$AGENT_ID/runs:stream" \
  -H "Authorization: Bearer $STAFFDECK_API_KEY" \
  -H "Idempotency-Key: crm-run-10001" \
  -H "Accept: text/event-stream" \
  -H "Content-Type: application/json" \
  -d "{
    \"input\": \"What are the travel reimbursement limits?\",
    \"session_id\": \"$SESSION_ID\",
    \"session_mode\": \"stateful\"
  }"
```

Each SSE `data` field contains JSON. Append `run.output.delta` text as it arrives. Replace it on `run.output.replace` if citations were repaired. `run.output.completed` marks completion.

For asynchronous processing, submit a job and read events later:

```bash
curl -X POST "$BASE/agents/$AGENT_ID/runs" \
  -H "Authorization: Bearer $STAFFDECK_API_KEY" \
  -H "Idempotency-Key: crm-run-10001" \
  -H "Content-Type: application/json" \
  -d "{
    \"input\": \"What are the travel reimbursement limits?\",
    \"session_id\": \"$SESSION_ID\",
    \"session_mode\": \"stateful\",
    \"metadata\": {\"business_id\": \"expense-1001\"}
  }"
```

For stateless requests, omit `session_id` and set `"session_mode": "stateless"`. The asynchronous endpoint returns HTTP 202 with a run job:

```json
{
  "id": "apijob_xxx",
  "kind": "run",
  "status": "queued",
  "stage": "queued",
  "progress": 0,
  "agent_id": "agent_xxx"
}
```

### 3. Check status, read results or cancel

```http
GET /runs/{run_id}
GET /runs/{run_id}/result
POST /runs/{run_id}:cancel
```

Job states: `queued`, `running`, `awaiting_input`, `succeeded`, `failed`, `cancelled`.

Successful results include:

```json
{
  "run_id": "apijob_xxx",
  "agent_id": "agent_xxx",
  "session_id": "session_xxx",
  "reply": "The travel reimbursement policy sets limits by expense category.",
  "citations": [],
  "tool_calls": [],
  "task_results": [],
  "awaiting_input": null,
  "session_state": {},
  "artifacts": []
}
```

### 4. Subscribe to server-sent events

```bash
curl -N "$BASE/runs/$RUN_ID/events" \
  -H "Authorization: Bearer $STAFFDECK_API_KEY" \
  -H "Accept: text/event-stream"
```

Reconnect with `Last-Event-ID` to resume the stream. The public trace includes intent, task frames, capability selection, tool results, citations and response stages.

Use `POST .../runs:stream` for an interactive response on one connection. Use `POST .../runs` and `GET .../events` for queues, reconnection or asynchronous consumers. Both use the same persistent run and Harness v3 runtime.

### 5. Download artifacts

```http
GET /runs/{run_id}/artifacts
GET /runs/{run_id}/artifacts/{task_frame_id}?path=report.md
```

Artifact paths are restricted to the task workspace. Relative paths cannot reach other tasks or server files.

## Resource endpoints

### Digital employees

```text
GET/POST  /agents
GET/PATCH /agents/{agent_id}
POST      /agents/{agent_id}:archive
GET/PUT   /agents/{agent_id}/models
GET/PUT   /agents/{agent_id}/resources
GET       /agents/{agent_id}/capabilities
```

Model endpoints accept and return existing `model_config_id` values without disclosing provider keys.

### Employee gallery

```text
GET  /gallery/agents
GET  /gallery/agents/{agent_id}
POST /gallery/agents/{agent_id}:add
```

`GET /gallery/agents` lists enabled, published employees, excluding the overall employee. The `added` flag shows whether the current account has selected that employee. Include an idempotency key when adding one:

```bash
curl -X POST "$BASE/gallery/agents/$AGENT_ID:add" \
  -H "Authorization: Bearer $STAFFDECK_API_KEY" \
  -H "Idempotency-Key: gallery-add-$AGENT_ID"
```

`:add` makes the employee available to your account without copying resources. To create an independently editable copy under My Digital Employees, use:

```bash
curl -X POST "$BASE/agents" \
  -H "Authorization: Bearer $STAFFDECK_API_KEY" \
  -H "Idempotency-Key: copy-gallery-$AGENT_ID" \
  -H "Content-Type: application/json" \
  -d "{\"name\":\"My Finance Assistant\",\"source_mode\":\"copy\",\"copy_from_agent_id\":\"$AGENT_ID\"}"
```

### SOPs

```text
GET/POST /agents/{agent_id}/sops
POST     /agents/{agent_id}/sops:generate
POST     /agents/{agent_id}/sops/{sop_id}:rewrite
PUT      /agents/{agent_id}/sops/{sop_id}
PATCH    /agents/{agent_id}/sops/{sop_id}
POST     /sops/{sop_id}:validate
POST     /sops/{sop_id}:publish
GET      /sops/{sop_id}/versions
GET      /sops/{sop_id}/versions/{version}/diff
POST     /sops/{sop_id}/versions/{version}:rollback
```

Generating, editing or rolling back an SOP creates a private employee draft. Publish the draft to make it active.

To protect writes such as approval submissions, set `"write_tool_failure": "handoff"` in `content.interruption_policy`, save and publish. If the outcome of a protected call is unknown, StaffDeck keeps the receipt and asks the employee owner or a tenant administrator to verify the result. The human reply records that verification. If the HTTP connection was never established, StaffDeck may retry once with the same tool and arguments.

### Knowledge

```text
GET/POST /agents/{agent_id}/knowledge-bases
PATCH    /agents/{agent_id}/knowledge-bases/{knowledge_base_id}
POST     /agents/{agent_id}/knowledge-bases/{knowledge_base_id}:search
POST     /agents/{agent_id}/knowledge-bases/{knowledge_base_id}/entries
POST     /agents/{agent_id}/knowledge-bases/{knowledge_base_id}/documents
GET      /agents/{agent_id}/knowledge-bases/{knowledge_base_id}/documents
GET      /agents/{agent_id}/knowledge-bases/{knowledge_base_id}/concepts
```

Knowledge searches return `citations`. Bulk text writes and file imports return persistent jobs.

### General skills, tools and MCP servers

```text
GET/POST /agents/{agent_id}/general-skills
POST     /agents/{agent_id}/general-skills/{slug}:publish
POST     /agents/{agent_id}/general-skills/{slug}:test

GET/POST /agents/{agent_id}/tools
PUT      /agents/{agent_id}/tools/{tool_id}
POST     /agents/{agent_id}/tools/{tool_id}:test

GET/POST /agents/{agent_id}/mcp-servers
POST     /agents/{agent_id}/mcp-servers/{server_id}:discover
POST     /agents/{agent_id}/mcp-servers/{server_id}:sync
```

Tool and MCP responses redact authorization headers, environment variables and connection credentials.

### Scheduled tasks

```text
GET/POST /agents/{agent_id}/scheduled-tasks
PATCH    /agents/{agent_id}/scheduled-tasks/{task_id}
POST     /agents/{agent_id}/scheduled-tasks/{task_id}:run
GET      /agents/{agent_id}/scheduled-tasks/{task_id}/runs
POST     /agents/{agent_id}/scheduled-tasks/{task_id}:pause
POST     /agents/{agent_id}/scheduled-tasks/{task_id}:resume
POST     /agents/{agent_id}/scheduled-tasks/{task_id}:archive
```

Scheduled tasks use the same Harness v3 runtime and SOP capability checks as chat.

## Request conventions

### Idempotency

When creating a run, session, SOP draft or knowledge import, send a unique key:

```http
Idempotency-Key: unique-request-id-from-the-caller
```

Reusing the same key, path and payload returns the original resource. A different payload returns `409 IDEMPOTENCY_CONFLICT`. Keys are retained for 24 hours by default.

### Concurrent updates

Employee, session and SOP draft responses include an `ETag`. Supply its value when updating the resource:

```http
If-Match: "current-etag"
```

A missing precondition returns HTTP 428. A stale ETag returns HTTP 412.

### Errors

Errors use `application/problem+json`:

```json
{
  "type": "urn:staffdeck:error:validation_error",
  "title": "VALIDATION_ERROR",
  "status": 422,
  "code": "VALIDATION_ERROR",
  "detail": "The request payload is invalid.",
  "request_id": "req_xxx",
  "errors": []
}
```

Supply `X-Request-ID` or let StaffDeck generate one. The ID appears in the response headers and error details.

### Verify webhooks

Webhook requests include these headers:

```http
X-StaffDeck-Event-ID: evt_xxx
X-StaffDeck-Timestamp: 1785811200
X-StaffDeck-Signature: v1=<hex-digest>
```

Compute the signature as follows:

```text
HMAC-SHA256(webhook_secret, timestamp + "." + raw_request_body)
```

Verify the timestamp window and signature against the original request bytes. Deduplicate deliveries by event ID.

## Current limitations

- Lists use `data` and `next_cursor`. Some endpoints always return `next_cursor: null`.
- ETags and idempotency cover core writes, but some management endpoints do not yet support them.
- The public API excludes provider keys, channel bot credentials, user administration and database management.
- Deletion archives resources. Permanent deletion is not available.
- The trace exposes auditable execution events, not private model reasoning.
