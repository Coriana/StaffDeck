# Feishu channel design

## Scope and setup

Connect an enterprise Feishu application to StaffDeck employees using the Feishu long connection. The initial design covers text in direct conversations and group messages that explicitly mention the bot. It reuses StaffDeck identities, sessions, history, routing and delivery records. Several applications may serve one StaffDeck tenant. Separate tenants must never share identities or conversations.

In the Feishu developer console, enable the bot, subscribe to `im.message.receive_v1`, choose long connections, grant direct-message, group-mention and sending permissions, then publish and install the app in the organization. The initial design does not require access to every group message. Unsupported payloads, edits and withdrawals must not create empty conversations. See the [message flow](backend/app/channels/feishu_path.md) for current processing.

## Connector and SDK

Pin `lark-channel-sdk==1.2.0`. Use `EventDispatcherHandler` and the WebSocket client for inbound events, and the official message API with StaffDeck-supplied UUIDs for delivery. The high-level `FeishuChannel` callback acknowledges events too early for a durable inbox. Keep private SDK methods, including connection teardown, in one compatibility layer. Verify dispatcher, loop and acknowledgment behavior against the pinned SDK. Include dynamically loaded `lark_channel` modules in desktop packages.

### Process isolation

The SDK uses a module-level event loop. Use `multiprocessing.get_context("spawn")` to give each active binding a separate child with one SDK client, one event loop and its own database connection. Import and initialize the SDK in the child. The parent owns reconciliation, health, shutdown, agent execution, the inbox worker, outbox and token cache. The child stages inbound messages only.

```text
ABSENT -> STARTING -> RUNNING -> STOPPING -> ABSENT
                     |                     -> CRASH_BACKOFF
                     -> CRASH_BACKOFF
```

Every control message includes `binding_id`, `config_revision`, `child_nonce` and `pid`. Accept `READY`, `CONNECTED`, `DISCONNECTED`, `DISPATCH_STARTED`, `DISPATCH_FINISHED` and `STOPPED` only for the current revision and nonce. Late events must not overwrite the replacement connection's state. The SDK owns reconnects. After three rapid crashes or watchdog timeouts, enter visible `CRASH_BACKOFF` with exponential delay. Resume after cooldown or manual retry.

The child reads and decrypts credentials from the database. Pass only binding identity and generation information at spawn. Keep application secrets and tokens out of arguments, environment, messages, logs and exceptions. The child holds an OS lock keyed by database path and binding ID until it exits. On parent pipe EOF or lease expiry, it shuts itself down. A new manager waits for the lock rather than terminating an unrelated process with a reused PID. Respect Feishu's 50-connection application limit.

### Reconfiguration and shutdown

Register channel managers behind `start()`, `stop(deadline)`, `ensure_binding()`, `pause_binding()`, `resume_binding()` and `wait_binding_stopped()`. For rotation, pause reconciliation, request graceful shutdown, join the child, escalate to terminate and kill if needed, confirm exit and lock release, commit new credentials, then start the replacement. A stop timeout leaves the stored credentials unchanged. Apply the same stop barrier to disable and delete.

Create the SDK client on the child's main thread. The control thread schedules `_disconnect()` on its event loop and stops the loop to unblock `start()`. Verify shutdown during reconnect sleep and callback processing. Global shutdown notifies all children first and uses a single absolute deadline for all joins and termination attempts. Report failure and retain the global connector lock if a child survives.

Desktop entry points call `multiprocessing.freeze_support()` inside the main guard before `main()`. Use a top-level, picklable worker target. A spawned worker must not launch a GUI, browser or application server.

## Message identity and routing

Use `event.message.message_id` as `ChannelInbound.event_id`. Feishu can redeliver the same message with a different `header.event_id`. Deduplicate on `(binding_id, event_id)`.

Use `sender.sender_id.open_id` as the external user ID, never a display name or an optional `user_id`. The identity key includes the StaffDeck tenant, channel, external account scope and external user ID. On credential creation, reserve the globally unique `external_account_key` as `feishu:app:<app_id length>:<app_id>`.

In the first staging transaction, reload the binding by ID and startup revision, validate `app_id`, set `provider_tenant_key` only if it is null, reread the stored value and verify it before inserting the event. Persist `identity_scope_key` as `app:<app_id length>:<app_id>:tenant:<tenant_key length>:<tenant_key>`. Use the dedicated database column as the authority, never a cached copy in `config_json`. Competing initial events with different tenant keys cannot both win. A mismatched event is acknowledged, discarded and logged without exposing credentials.

Pinning the tenant does not increment `config_revision`. Check that revision before staging to reject callbacks from replaced connections. Once committed, a message remains valid across secret rotation if application, tenant and account identity still match. Preserve the original revision for diagnostics.

| Conversation | Session identity | Delivery target |
| --- | --- | --- |
| Direct | `open_id` | New message with `receive_id_type=open_id` |
| Group | `chat_id` | Reply to the source `message_id` |
| Topic | `(chat_id, thread_id)` | Reply to the source in its thread |

Use the topic key only when Feishu provides `thread_id`. Keep `thread_id` and `external_conv_id` explicit on `ChannelInbound`. Save the target with the inbound event. A failed group reply must not fall back to an unrelated new group message.

## Durable inbox

Feishu expects a response within three seconds. Keep HTTP calls, user provisioning and agent execution outside the synchronous callback. For each complete DATA frame:

1. Arm the monotonic watchdog. Decode and validate required identifiers, sender, text and mentions. Reject app, bot and self-senders. In groups, remove only this bot's mention placeholder and retain other mentions. Ignore empty text.
2. Use `stage_inbound` to persist `ChannelInboundEvent(status=received)` in a short transaction. Use a dedicated SQLite staging engine with `NullPool` or a single connection. Keep its busy timeout shorter than the watchdog.
3. Acknowledge only after commit or a recognized duplicate. Disarm the watchdog after `await conn.send()` completes. The child monitors the active frame; the supervisor independently monitors its deadline.
4. Notify the parent. This is only a latency optimization. On startup and during periodic scans the worker must recover committed events without any in-memory notification.
5. `process_staged_inbound` claims a row by primary key using `received → processing` as a conditional update. Reuse normal identity, routing, turn, outbox and crash-recovery logic. Stop accepting callbacks before draining the worker.

The replay envelope must be sufficient without the SDK. `raw` is diagnostic only and follows the retention policy. Support the current and existing stored schema versions and report unknown versions explicitly.

```json
{
  "schema_version": 1,
  "inbound": {
    "message_id": "...",
    "app_id": "...",
    "tenant_key": "...",
    "external_account_key": "...",
    "identity_scope_key": "...",
    "sender_open_id": "...",
    "sender_name": "...",
    "chat_type": "p2p|group",
    "chat_id": "...",
    "thread_id": "...",
    "root_id": "...",
    "text": "Text after removing the bot mention",
    "target": {}
  },
  "raw": {}
}
```

| Condition | Wire response | StaffDeck action |
| --- | --- | --- |
| Committed event | ACK | Wake the worker |
| Duplicate binding and message | ACK | Do not create another turn |
| Unsupported message, no mention, self-sender or empty text | ACK | Ignore and count |
| Malformed JSON or missing required IDs | ACK | Discard and log limited diagnostics |
| Wrong app or tenant, inactive binding or old generation | ACK | Reject without mutating the binding |
| Database busy, unavailable or commit failed | NACK | Roll back and allow redelivery |
| Unexpected staging failure | NACK | Report and allow redelivery |

Test the actual response frame and verify committed data through an independent connection. An SDK handler's Python return value is insufficient proof of acknowledgment.

## Outbound messages

`service_outbox` calls `send(binding, target, text, *, idempotency_key=None)` with the stored `target_json` and delivery key. For each chunk use `sha256("<delivery idempotency key>:<chunk index>")[:40]` as its stable UUID. Different chunks need different keys. The same chunk retains its key across retries. Keep retries under outbox control.

Record `first_attempt_at`. For interrupted `sending` rows, retry with the same UUIDs only within the conservative 55-minute threshold of Feishu's one-hour deduplication window. This also covers partial delivery. Outside that window mark uncertain sends `failed` with `remote_state_unknown` and request manual verification. Do not promise exactly-once delivery beyond the provider window.

### Progress cards

`channel_feishu_trace_enabled` enables live progress by default. Set `trace_enabled: false` on a binding to opt out. Before the turn, `FeishuTraceStreamer.start()` creates an interactive card. The event sink forwards public workflow, tool and knowledge progress to `on_event`. Update the existing card with a throttled `PATCH /im/v1/messages/{message_id}`. Finish or abort the card when the turn ends.

Card updates are best effort. Log failures without interrupting the turn or the durable text reply. A crash can leave a stale running card. Card updates are not replayed.

### Tokens and failures

Cache `tenant_access_token` by external account, provider tenant and configuration revision. Refresh five minutes before expiration and coalesce concurrent refresh requests. Invalidate the previous generation when credentials change. Refresh and retry at most once on an expired token or HTTP 401.

Treat 429, 5xx, timeouts and broken connections as transient. Treat known permission, recipient and invalid-reply errors as permanent. Inspect the Feishu business `code` even on HTTP 200. Success requires `code == 0`. Use bounded retries for unknown provider errors and redact credentials everywhere.

## Console and persistence

The `feishu` channel uses credential mode with `app_id` and `app_secret`. Validate them through Feishu and obtain the bot `open_id` and name before saving. Encrypt the secret. Only `app_id`, `bot_open_id` and `bot_name` are public configuration fields. `FeishuSetup.tsx` provides setup instructions, connection status and reconnect controls.

Changes span the adapter, process supervisor, runtime, channel registry, intake, outbox, identity service, channel API, database models and migration, frontend types and packaging. Keep shared changes limited to durable intake and adapter idempotency. Preserve existing WeChat and WeCom behavior.

## Verification

- Use a local WebSocket endpoint and the pinned SDK with real P2 DATA frames. Check the acknowledgment matrix, including slow dispatch, SQLite locks, delayed commits and delayed sends. Two bindings must each respond or time out independently even when SQLite serializes writes.
- At `BEFORE_COMMIT`, simulate process exit and verify zero rows. During the SQLite `COMMIT` trace, verify database integrity without assuming a particular disk-flush point. At `AFTER_COMMIT_BEFORE_ACK`, verify exactly one row after redelivery. At `ACK_WRITTEN`, confirm recovery without the parent notification.
- Cover concurrent tenant pinning, cross-tenant identity separation, mention filtering, direct, group and topic routing, duplicate events, replay after rotation and unsupported envelope versions.
- Exercise two independent apps, repeated reconnects, stale IPC, crash backoff and shutdown during callbacks. Stop the parent at every cutover point and verify that the replacement never opens a second connection for the same binding.
- Check token isolation, early refresh, rotation, provider error mapping, stable chunk UUIDs and recovery beyond the deduplication window. Inspect process arguments, environment, IPC, logs, API responses and snapshots for secrets.
- Test the packaged macOS and Windows worker entry points, shared data directory resolution and independent child shutdown. Rehearse migration, restart and rollback with existing WeChat and WeCom sessions and deliveries. Start no Feishu worker before migration finishes.
- With two test users and a test group, verify direct replies, explicit mentions only, redelivery after a failed commit, network recovery, restart after acknowledgment, and silence after disable or deletion. Check both conversation logs and the connection indicator.

## Official references

- Long Connection Configuration: <https://open.feishu.cn/document/ukTMukTMukTM/uYDNxYjL2QTM24iN0EjN/event-subscription-configure-/request-url-configuration-case>
- Event subscription overview: <https://open.feishu.cn/document/server-docs/event-subscription-guide/overview>
- Receive messages: <https://open.feishu.cn/document/server-docs/im-v1/message/events/receive>
- Send Message: <https://open.feishu.cn/document/server-docs/im-v1/message/create>
- Reply Message: <https://open.feishu.cn/document/server-docs/im-v1/message/reply>
- Official Python SDK: <https://github.com/larksuite/channel-sdk-python>
