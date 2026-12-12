# Feishu message flow

A direct message and a group mention follow the same path once the bot mention has been removed. See the [connector design](../../../development-feishu-channel.md) for the acknowledgment deadline, identity rules, crash recovery and verification plan.

## 1. Receive the event in the connector process

`feishu_runtime.py` runs one WebSocket client per binding. `ProductionClient._handle_data_frame` starts the watchdog when a complete frame arrives. `EventDispatcherHandler` dispatches `im.message.receive_v1` to the receive callback.

`_normalize_event` checks the app, tenant, message ID and sender `open_id`. It ignores messages from bots, unsupported types and empty content. It accepts text, images, files and rich posts. A group message must mention this bot. Strip this bot's placeholder while retaining other mentions and the original reply target.

The resulting `ChannelInbound` uses `message_id` as the event ID. A direct reply targets `open_id`; a group or topic reply targets the original message. For attachments, retain the resource key, type and message ID needed to download the file.

`stage_feishu_inbound` in `service_feishu_inbox.py` validates the active binding, configuration revision, application and identity scope. It pins the provider tenant on first use, encodes the replay envelope and inserts a `ChannelInboundEvent` with status `received`. The unique binding and event ID prevent duplicate turns. Commit before acknowledging the event. For a newly staged row, `INBOX_STAGED` sends the primary key to the parent over the control pipe.

## 2. Claim the durable inbox row

`feishu_process.py` notifies the parent intake worker. Startup and periodic scans recover received rows even if that notification was lost. Only the worker that changes the row from `received` to `processing` may proceed.

`service_intake.py` decodes the stored envelope, checks the application and tenant against the binding again and reconstructs `ChannelInbound`. A received reaction can be queued as a separate `ChannelDelivery`. The worker then calls `process_inbound` with the staged event ID.

## 3. Resolve the user and run the turn

1. Handle channel commands, including `/bind`, `/list`, `/switch` and `/handoff_reply`. A handled command produces a notice or reply without starting another agent turn.
2. Resolve the external identity by account scope and `open_id`. Reuse or provision the local user. Check for an existing client turn before replaying work after a crash.
3. Resolve the current employee and apply optional auto-routing. A team binding routes to its current leader. Reuse or create the session by binding, external conversation and employee. Keep the original delivery target with the event.
4. Serialize turns in the same session. Build `ChatTurnRequest` with the tenant, user, employee, session, message and `client_turn_id=inbound.event_id`. The channel attachment bridge supplies supported files.
5. When progress cards are enabled, `FeishuTraceStreamer.start()` creates a running card. `AgentLoop` forwards public events to `streamer.on_event`. Card updates are throttled and do not determine whether the reply succeeds.
6. Harness v3 claims the turn, saves the user message, loads history, plans task frames and runs permitted actions. It records tool results, attachments and the assistant response. Finish or abort the progress card as appropriate.
7. Mark the event `done` and set `processed_at`, or record a failure and queue an error notice.

## 4. Deliver the reply

The final reply enters `service_outbox.py` as a pending `ChannelDelivery`. `run_delivery_daemon` picks up due records. Before calling the adapter, it validates the binding, session and account. `adapter.send` uses the saved target and stable delivery key. The Feishu adapter creates a direct message or replies to the original group message.

Successful delivery moves the record to `delivered`. Transient failures follow the retry policy; permanent or exhausted failures become `failed`. Once a response has been delivered, queue removal of any processing reaction. The progress card and durable text reply are independent.

```text
Feishu WebSocket
  -> connector: validate, normalize, commit inbox row, acknowledge
  -> parent: claim, replay, route, resolve session
  -> Harness v3: plan, execute, save result
       -> optional progress card
  -> outbox: deliver reply, remove processing reaction
```
