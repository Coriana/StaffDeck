# StaffDeck model API protocols: design and rollout

## 1. Background and review decision

In the original implementation, `provider` was a free-text label. All requests went through `client.chat.completions.create(...)`, even when the label was `anthropic`. Some background jobs also copied configuration fields into `SimpleNamespace` by hand, losing protocol-specific options. A bad configuration could appear valid until the first business request.

The design review approved selecting a driver by wire protocol behind one application interface. It blocked a production rollout until verification, default-model consistency, stream cleanup, packaging and rollback are covered. This is a staged implementation plan. A design review alone cannot authorize a release. The gates in section 19 and a rollback rehearsal are prerequisites for a limited rollout.

## 2. Goals

Preserve existing Chat Completions behavior. Support text, streaming, image input and JSON generation through Anthropic Messages and Gemini Generate Content. Use the same configuration in every foreground and background model call. Include desktop deployment, error reporting, migration, telemetry and recovery in the design.

## 3. Scope

This work concerns the API protocol independently of the model brand, hosting provider or gateway. StaffDeck retains its agent loop, SOP state machine and `ToolExecutor`. The first release does not add another vendor-native tool loop, automatic protocol detection, cross-protocol failover or OpenAI Responses. Keep unimplemented protocols out of both UI choices and API validation.

## 4. Protocol selection

```python
class ModelApiProtocol(StrEnum):
    OPENAI_CHAT_COMPLETIONS = "openai_chat_completions"
    ANTHROPIC_MESSAGES = "anthropic_messages"
    GEMINI_GENERATE_CONTENT = "gemini_generate_content"
```

| Endpoint | `api_protocol` |
| --- | --- |
| OpenAI Chat Completions, self-hosted Qwen `/chat/completions` or a Chat-compatible Claude gateway | `openai_chat_completions` |
| Anthropic Messages or a proxy implementing that API | `anthropic_messages` |
| Google Gemini Generate Content or a compatible enterprise proxy | `gemini_generate_content` |

OpenAI Responses is a separate protocol. Reserve `openai_responses` for a future driver.

## 5. Stored configuration and migration

### 5.1 Authoritative fields

```text
api_protocol VARCHAR NOT NULL DEFAULT 'openai_chat_completions'
trust_status VARCHAR NOT NULL DEFAULT 'unverified'
verified_at DATETIME NULL
verified_fingerprint VARCHAR NULL
verification_attempt_id VARCHAR NULL
verification_started_at DATETIME NULL
verification_attempt_status VARCHAR NOT NULL DEFAULT 'idle'
verification_attempt_error_code VARCHAR NULL
config_revision INTEGER NOT NULL DEFAULT 1
security_revision INTEGER NOT NULL DEFAULT 1
key_revision INTEGER NOT NULL DEFAULT 1
protocol_options_json JSON NOT NULL DEFAULT '{}'
```

Only `api_protocol` selects the driver. Trust determines whether a configuration can run. Verification attempts record individual tests separately so a failed retest does not silently replace a previously verified identity.

### 5.2 Legacy clients

Migrate historical rows to Chat Completions because that was the only protocol the old runtime actually used. Keep `provider` as a deprecated response field during the compatibility period. At the API boundary, accept `provider=openai_compatible` as an alias for Chat Completions. Reject other legacy values and conflicting `provider`/`api_protocol` combinations with HTTP 422. The new console reads and sends `api_protocol`. Remove the old column in a later release.

### 5.3 Protocol options and changes

Store options in separate `protocol_options_json` partitions. A switch preserves inactive partitions. Each driver may read only its own:

```json
{
  "openai_chat_completions": {},
  "anthropic_messages": {}
}
```

The platform owns `model`, `messages`, `system`, `max_tokens`, `temperature`, `stream` and `tools`. Options must not override them. Anthropic initially accepts no extension fields. Chat accepts only `thinking`, with a required `type` of `enabled` or `disabled` and an optional boolean `clear_thinking`. Reject unknown keys, extra nesting and invalid types with `422 MODEL_PROTOCOL_OPTIONS_INVALID`. Only the driver constructs the final `extra_body.thinking`.

Map compatible `extra_body_json` to the Chat partition, including empty objects. Preserve unsupported historical values in `legacy_unmapped_options`. Only the isolated `legacy_trusted` Chat adapter may send the original untyped body. Flag these settings in the console and logs. Before editing the connection, the administrator must convert or remove untyped options. Retain the adapter until no such configurations remain. Test this migration with valid values, wrong types and unknown fields.

Changing the protocol, base URL, model, API key or active option partition increments `config_revision` and `security_revision` in one transaction. Set `trust_status=unverified`, clear `verified_at` and `verified_fingerprint`, disable the configuration and remove its default status, even if the request also asks to enable it. Increment `key_revision` only when the key actually changes. A blank key on edit preserves the existing key.

Adjusting `temperature` or `max_output_tokens` changes only `config_revision` after protocol-specific validation. Tuning these values does not change the connection identity.

### 5.4 Verification

Create every new configuration disabled, unverified and non-default, including the first one for a tenant. The sequence is **save → verify capabilities → activate**. A failed step leaves the configuration inactive. Previously enabled Chat configurations retain their settings as `legacy_trusted`; other historical configurations start unverified. Legacy trust applies only to the existing Chat connection.

```text
unverified --Test successful--> verified
verified --Configure Change--> unverified
legacy_trusted --Key configuration changes--> unverified
legacy_trusted --Authentication successful--> verified

idle/failed/succeeded -> verifying -> succeeded | failed
```

Compute the fingerprint from canonical values:

```text
SHA-256(api_protocol, normalized_base_url, model, key_revision,
        current_protocol_options, security_revision)
```

A verified configuration may run only if the current fingerprint matches the verified value, including the security revision. Assign a fresh attempt ID for each test. Apply results only with this condition:

```sql
WHERE security_revision = :started_security_revision
  AND verification_attempt_id = :attempt_id
  AND verification_attempt_status = 'verifying'
```

A newer attempt supersedes an older one. After 15 minutes, an atomic takeover can mark a stalled attempt as timed out and start another. A failed or ongoing retest does not revoke previously established trust while the connection identity remains unchanged. Successful verification moves legacy or unverified configurations to `verified`; an administrator must explicitly reactivate a disabled configuration.

### 5.5 One default per tenant

Disabling a model also clears `is_default` in the same transaction. To set a default, check the target revision, trust and enabled state, clear the previous tenant default, set the new one and verify the affected row counts before committing.

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uq_model_configs_tenant_default
ON model_configs(tenant_id) WHERE is_default = 1;
```

Before creating this index, remove all disabled defaults. If several enabled defaults exist, keep the first by `updated_at DESC, id ASC` and log the repair. Do not invent a default when none exists. Use `BEGIN IMMEDIATE` and revision checks on SQLite.

### 5.6 Migration and version compatibility

Back up the database and record migration duration and write-lock time. The supported migration path is SQLite. In one `BEGIN IMMEDIATE` transaction:

1. Inspect `PRAGMA table_info(model_configs)`, the partial index, schema invariants and the `app_data_migrations` marker (proposed ID `model_api_protocols_v1`).
2. Add missing columns with compatible defaults, without removing legacy columns. Backfill protocols, revisions, trust and options for the initial migration.
3. Repair defaults, create the partial index and reject null or unknown protocols. Write the marker last. If a marker already exists, repair incomplete schema or invariants without resetting verified data.
4. Verify that both a second startup and a restart after interruption are safe. Other databases require their own migration scripts.

Deploy a Chat-only compatibility release first. It understands the new fields, rejects non-Chat execution and does not offer non-Chat creation. Only then enable new drivers. An older runtime that ignores `api_protocol` could send the wrong request format. Automatic rollback must stop at the compatibility release.

| Client and server | Expected behavior |
| --- | --- |
| Old client, compatibility server | Existing Chat configurations remain usable. |
| New client, compatibility server | Only Chat is selectable and executable. |
| New client, multi-protocol server | New protocols require successful verification. |
| Feature disabled | Keep inactive configurations and continue serving Chat. |
| Compatibility server after downgrade | Ignore non-Chat defaults and refuse non-Chat execution. |

## 6. One runtime configuration

```python
@dataclass(frozen=True)
class ResolvedModelConfig:
    id: str | None
    api_protocol: ModelApiProtocol
    base_url: str | None
    api_key_encrypted: str
    model: str
    temperature: float
    max_output_tokens: int
    protocol_options: Mapping[str, Any]
    config_revision: int
    security_revision: int
```

```python
def resolve_model_config_for_runtime(
    db: Session, tenant_id: str, config_id: str
) -> ResolvedModelConfig:
    ...

def resolve_model_config_for_verification(
    db: Session, tenant_id: str, config_id: str, attempt_id: str
) -> ResolvedModelConfig:
    ...
```

The two resolvers must reload the current row by tenant and configuration ID. The runtime resolver checks revisions, protocol, options, enablement and trust. The verification resolver additionally checks the current attempt and allows a test of a disabled configuration without making it available to business calls. Do not accept a stale ORM row or share mutable option dictionaries.

Use the immutable snapshot in chat, routing, step execution, reflection, response generation, knowledge search and discovery, skill generation and editing, general skill selection and review, memory, feedback, scheduled tasks, session titles and background workers. To adjust only the output limit:

```python
dataclasses.replace(config, max_output_tokens=...)
```

## 7. Driver interface

### 7.1 Requests

```python
@dataclass(frozen=True)
class ModelRequest:
    system_prompt: str
    messages: tuple[ModelMessage, ...]
    temperature: float
    max_output_tokens: int
    json_mode: bool = False
    protocol_options: Mapping[str, Any] = field(default_factory=MappingProxyType)
    cancellation: CancellationToken | None = None
```

```python
@dataclass(frozen=True)
class ModelMessage:
    role: Literal["user", "assistant"]
    parts: tuple[TextPart | ImagePart, ...]
```

Keep text and image parts in order. Normalize messages after token trimming and before protocol mapping. Where the protocol requires alternating roles, combine adjacent messages by concatenating their blocks, retaining images and intermediate messages. Drop empty assistant blocks.

### 7.2 Responses and streaming

```python
@dataclass(frozen=True)
class ModelResponse:
    text: str
    response_id: str | None
    stop_reason: str | None
    usage: ModelUsage
```

```python
@dataclass(frozen=True)
class ModelUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
```

Map driver events to a common internal stream. Business code receives only text from `generate_text_stream()`. A missing usage event means unknown metrics, not a failed request.

Use a context manager or `finally` to close each SDK stream, including on `GeneratorExit`. An SSE relay disconnect leaves an independent background task running for reconnection. Explicit cancellation must reach the worker and driver and close an active stream or transport immediately, even while waiting for the next chunk. Close resources on application shutdown where possible. Record explicit cancellation as `cancelled`.

Retry empty streams only before the first visible token. Never replay a partially displayed response. Only one layer controls retries; disable automatic SDK retries where StaffDeck owns the budget.

### 7.3 Driver methods and errors

```python
class ProtocolDriver(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse: ...
    def stream(self, request: ModelRequest) -> Iterator[ModelStreamEvent]: ...
```

```python
class UnsupportedRequestFeature(LLMError):
    feature: Literal["native_json"]

class ModelCallError(LLMError):
    def __init__(self, *, category, safe_user_message, status_code,
                 request_id, retryable, api_protocol):
        super().__init__(safe_user_message)
        ...
```

Initialize `Exception.args` explicitly and expose structured metadata as read-only properties. `str(error)` must contain only the safe message. Only an explicit rejection of the native JSON option may raise `UnsupportedRequestFeature("native_json")` and cause a retry without it. Generic 400, 401, 403, 404, 429 and timeout responses do not qualify.

Drivers translate requests, responses and errors. The platform handles JSON repair, routing, tools, SOP transitions and session persistence.

## 8. OpenAI Chat Completions

Preserve existing Chat requests, endpoint handling, system messages, ordered image parts (`image_url`), streaming deltas, usage and typed thinking options. Try `response_format={"type":"json_object"}` for JSON output when supported. Retain compatibility tests for existing gateways and the legacy adapter.

## 9. Anthropic Messages

Send `system` at the top level, with only `user` and `assistant` messages, `max_tokens` and `temperature`. Do not send Chat options, thinking or tools in this initial driver. Concatenate all text blocks, excluding thinking blocks. Map text deltas to `text_delta`; record response ID, stop reason, latency to first text, event count and usage. Treat thinking without text as empty output.

### Images

Convert supported image data URLs to Anthropic base64 source blocks. An example input:

```json
{"type":"image_url","image_url":{"url":"data:image/png;base64,..."}}
```

Accept JPEG, PNG, GIF and WebP. Reject malformed data URLs and remote URLs without fetching them. Strictly decode base64 before measuring: at most 5 MiB per image, six images per request, 18 MiB total image data and 25 MiB for the serialized request. Boundary values are valid. Check limits before sending.

### JSON

Ask for a JSON object only. Do not send OpenAI `response_format`. Reuse `_loads_llm_json()` and the platform repair payload. `generate_json()` accepts an optional `validator: Callable[[dict], T]`. One 120-second deadline covers the first call and at most two repair calls. Each request timeout is the smaller of the configured timeout and remaining budget. Only parsing errors and controlled schema validation failures qualify for repair.

## 10. Gemini Generate Content

Use HTTPX with `POST {base_url}/v1beta/models/{model}:generateContent` or `:streamGenerateContent?alt=sse`. Preserve standard `x-goog-api-key` authentication and the LLM Center bearer header. Map system content to `systemInstruction`, user and assistant to `user` and `model`, and consecutive messages to ordered parts. Map temperature and output limits to `generationConfig.temperature` and `maxOutputTokens`. Request JSON with `responseMimeType=application/json`.

Convert SSE `data:` events to the common stream. Exclude `thought=true` parts. Convert image data URLs to `inlineData` with the same limits. Never forward Chat `extra_body` or thinking settings.

## 11. Application interface

```python
generate_text(..., cancellation=None) -> str
generate_text_stream(..., cancellation=None) -> Iterator[str]
generate_json(..., validator=None, cancellation=None) -> T | dict[str, Any]
```

`LLMClient` projects messages into the standard request and selects the configured driver. It owns retries, JSON repair, telemetry and public errors. A failed request never triggers an automatic protocol switch.

## 12. Console

The model settings page and first-run dialog use a shared, fixed protocol selector. Display human-readable protocol names, endpoint hints and trust status. Never silently overwrite a custom base URL when the protocol changes. Explain the effects on activation and default status. Display capability results and safe errors in English. Keep unavailable protocols out of the list.

## 13. Configuration API

Validate protocol, HTTP(S) base URL, model, key, option partition and token limit. Reject missing keys on creation. Accept temperatures in `0..2` for Chat and `0..1` for Anthropic. Preserve existing Chat values during migration.

The connection test uses the saved driver. A basic text probe establishes connectivity. Activation requires text, streaming and minimal business JSON to succeed. Mark images unverified unless tested separately. Run probes in sequence with SDK retries disabled, one request each, within a shared 90-second deadline. Continue after a failed probe if time remains.

| Probe | Output token limit | Connect / read / total seconds |
| --- | ---: | --- |
| `text` | 32 | 5 / 20 / 25 |
| `stream` | 32 | 5 / 20 / 25 |
| `json` | 128 | 5 / 30 / 35 |

A completed diagnostic returns HTTP 200 with `attempt_id`, `trust_status`, `attempt_status` and `capabilities[]`. Each entry includes `id`, `success`, `error_code`, `latency_ms` and a sanitized `request_id`. Use normal 4xx errors for missing resources, inadequate permissions, invalid state or malformed requests.

## 14. Business call errors and credentials

| Category | HTTP | Code | Meaning |
| --- | ---: | --- | --- |
| authentication | 422 | `MODEL_AUTHENTICATION_FAILED` | Invalid API key |
| permission | 422 | `MODEL_PERMISSION_DENIED` | Model access denied |
| not_found | 422 | `MODEL_ENDPOINT_NOT_FOUND` | Unknown endpoint or model |
| rate_limit | 429 | `MODEL_RATE_LIMITED` | Rate limit or quota exceeded |
| timeout | 504 | `MODEL_TIMEOUT` | Request timed out |
| invalid_request | 422 | `MODEL_INVALID_REQUEST` | Parameters incompatible with the protocol |
| empty_output | 502 | `MODEL_EMPTY_OUTPUT` | No usable text |
| upstream | 502 | `MODEL_UPSTREAM_ERROR` | Service unavailable |
| unsupported_protocol | 422 | `MODEL_PROTOCOL_UNSUPPORTED` | Protocol not implemented |

Return `code`, `category`, a safe `message`, `retryable`, `api_protocol` and a sanitized `request_id`. The UI relies on stable codes rather than provider wording. Redact API keys, authorization headers, image payloads and credentials in all logs. Do not expose upstream response bodies or request headers. Reject URL user information. Log only the endpoint host and port. Desktop installations may use local services and corporate proxies. Hosted deployments enforce the server's network access policy.

## 15. Observability and rollout

Record these fields per call:

```text
api_protocol
model
endpoint_host
request_kind
stream
input_tokens
output_tokens
total_tokens
cache_read_tokens
cache_write_tokens
stop_reason
provider_response_id
latency_ms
ttft_ms
```

Preserve `chat.completions` and `cached_input_tokens` for existing dashboards. Add `anthropic.messages` and map cache reads to the common metric, keeping read/write details optional. Avoid high-cardinality labels such as full URLs, user messages and request bodies.

Evaluate 5-, 15- and 60-minute windows every five minutes against the same workflow's previous seven days of Chat traffic. With fewer than 100 samples, warn only. At 100 samples in 15 minutes, pause expansion and block new Anthropic defaults after two consecutive evaluations with any of these results:

- Success below 98% or more than two percentage points below Chat.
- Rate limits above 5%, empty outputs above 1% or final JSON failures above 2%.
- P95 latency or time to first token above 1.5 times the Chat baseline.

If the comparison sample is too small or the baseline is zero, warn on relative metrics and retain the absolute thresholds. Alert operators without interrupting active requests. Require a healthy 60-minute window and explicit administrator action to resume. Record threshold changes.

## 16. Desktop dependencies

For the official Anthropic SDK, pin a tested dependency range in `backend/pyproject.toml`, update PyInstaller imports and check `httpx`, `pydantic`, certificate bundles, proxies and enterprise CAs. An HTTPX implementation would instead own streaming events, API versions and error translation. Exercise the actual production driver inside each final desktop package.

In test builds only, run `staffdeck --protocol-smoke anthropic_messages --base-url http://127.0.0.1:<port>` against the local contract server. Permit only loopback and a fixed test credential. Reject supplied keys, never print the token and exclude this entry point from production builds.

## 17. Implementation sequence

1. Ship schema expansion, option migration, configuration snapshots, trust checks and the Chat-only compatibility release.
2. Extract the Chat driver and compare request, response, streaming and failure behavior with the original.
3. Enable new drivers behind capability verification and shared UI validation. Rehearse downgrade before rollout.
4. Update the README, onboarding, training and release documentation. Add Responses separately after its driver and contract tests exist.

## 18. Testing

Cover role mapping, mixed text and image order, boundary sizes, native JSON rejection, validation repair, empty streams, missing usage, provider errors, cancellation and cleanup. Test the production driver with the pinned SDK against a local protocol server. Include ordinary chat, router and step JSON, knowledge, general skills, history, titles and background calls. Check race conditions between edits, verification attempts, default changes and disablement. Rehearse upgrades, interrupted migrations, repeated startup and rollback with existing configurations.

Use Vitest and Testing Library for shared forms and Chromium with an isolated SQLite service for browser tests. Verify that both configuration flows offer identical protocols, preserve custom endpoints, invalidate trust correctly and display stable errors. The release candidate also needs restricted live-service tests for text, streaming and a router or step JSON request. Record the date, model and outcome.

## 19. Release gates

Require passing backend, frontend build, English-source, component, integration, protocol, migration, concurrency and secret-redaction checks before release. Verify final packages on Apple Silicon, Intel macOS, Windows and Linux, including SDK imports and upgrade behavior. Require a clean, identified build baseline, successful live-service checks and current English instructions. Release jobs must enforce these dependencies.

## 20. Rollback

Restore a verified Chat default and disable affected configurations. Roll back only to the compatibility release, retaining new columns, keys and option partitions. To cross that version boundary, first rehearse and run a database downgrade that removes non-Chat defaults, disables unsupported configurations and verifies a working Chat default. Keep the pre-migration backup.

## 21. Acceptance

An administrator can select, verify, activate and set a supported protocol as the default. Business and background paths use that protocol consistently. Existing Chat installations continue operating, credentials remain protected, unsupported features are rejected explicitly, and recovery is reproducible from final packages.
