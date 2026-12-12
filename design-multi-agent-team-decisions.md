# Multi-agent teams: decision record v1.1

**Dates:** August 10, 2026 (v1); August 11, 2026 (v1.1, following user testing).

This record captures the original five design decisions for moving from individual digital employees to teams. Revision 1.1 introduced scored bidding rounds and integrated team conversations into the workspace. The decisions describe the scope of that release.

## Human oversight

Use **Project Lead** in the product. Keep `TL` for internal roles, fields and API compatibility. People can review assignments, override a bid decision, inspect work, revise a verdict and manage shared notes.

## 1. Project lead

The lead is a digital employee with a team role. A human operator can intervene through the console. A human-only lead would remove automated coordination; a fully autonomous lead would make misrouting and repeated wake-ups harder to contain. The mixed model supports the whole workflow while allowing oversight.

## 2. Task assignment and bidding

The lead may assign an employee directly. Otherwise, when at least two candidates are available, invite up to three to bid. This avoids abandoned tasks and makes selection auditable without an open-ended debate.

`bid_rebuttal_rounds` defaults to three rounds. Set it to zero for a direct award. Candidates make a proposal in the first round and respond to other proposals in later rounds. After each round the lead scores each candidate from 0 to 10. If a score cannot be obtained, use 5 so the round can finish.

The progress indicator uses actual scores: `HP = max(0, 100 - 3 × sum(10 - score))`. When a candidate reaches zero, record `bid_eliminated`. Stop early if at most one candidate remains. After the last round, the lead selects one remaining candidate using `bid_award`. If a candidate fails or times out, use the material already submitted.

## 3. Task conversations and review

Give each `(team, task)` a separate Harness session. Inject the task description, bid history, relevant team notes and roster. The member returns a structured report and proposed shared notes, and a wake event requests the lead's review. The lead can approve, request revisions or escalate.

Tasks progress in the background. One member executes tasks serially by default, subject to a team-level concurrency setting. Independent teams can proceed in parallel. A unified thread list lets a person move between tasks without combining unrelated histories.

Revision 1.1 adds `team_id` to `ChatSession` through a SQLite migration. `/api/chat/turn` and `/api/chat/stream` identify interactive leader conversations, supply team context and reuse `process_tl_reply` for assignment processing. Open the conversation at `/workspace/chat/:sessionId` or follow a task link from the board. This replaces the proposed one-shot chat panel.

## 4. Shared team notes

The team blackboard is private to the team. During review the lead accepts, edits or rejects the member's suggestions. This avoids unrestricted writes and a separate approval call per suggestion. Members receive the most relevant notes at startup and can use the `blackboard` query tool.

Parse proposals, normalize and deduplicate the content, merge or update existing notes, store the structured entries, link to the originating task reports and refresh the index. High-value entries can enter the full `INGEST_STAGES` knowledge-base workflow in `backend/app/knowledge/service.py`.

## 5. Permissions and acceptance

Anyone who may create an employee may create a team and becomes its owner. Other roles are collaborator and member. The owner can replace the lead. Only people can move information between teams. Separate administrator approval and channel integration were outside the scope of v1.

The acceptance scenario starts with a person requesting work from the lead. The lead breaks it into tasks, records bids and assigns the winner. The winner submits a report and proposes notes. The lead reviews the work, a human can override the decision, and overdue tasks escalate. Every transition must be auditable, with no lost tasks.

## Proposed tables

| Table | Purpose and key fields |
| --- | --- |
| `teams` | `id`, `tenant_id`, `name`, `description`, `owner_user_id`, `config_json` (concurrency, rounds, timeout), `status`, `created_at`, `updated_at` |
| `team_members` | `id`, unique `(team_id, agent_id)`, `role` (`leader` or `member`), `joined_at` |
| `team_tasks` | `id`, `team_id`, `parent_task_id`, `title`, `description`, `priority`, `status`, `created_by`, `suggested_agent_id`, `assignee_agent_id`, `session_id`, `timeout_at`, `report_json`, `review_json`, optimistic `version` |
| `team_task_bids` | `id`, `task_id`, `agent_id`, `round`, `kind` (`statement` or `rebuttal`), `content`, `score`, `score_rationale` |
| `team_task_events` | Audit trail: `task_id`, `actor_type`, `actor_id`, `event_type`, `payload_json` |
| `team_blackboard_entries` | `id`, `team_id`, `content`, `tags_json`, `source_agent_id`, `source_task_id`, `citation_json`, `status` (`pending_review`, `active` or `archived`), `pinned` |
| `team_wake_events` | `team_id`, `target_agent_id`, trigger type, `payload_json`, `status` |

Task states: `pending`, `bidding`, `in_progress`, `review`, `rework`, `done`, `cancelled`, `escalated`.

## Runtime responsibilities

Reuse Harness sessions and runs. Link tasks to sessions using `team_tasks.session_id`. State changes generate durable wake events for the leader or member. Process them like scheduled triggers rather than keeping a process alive per task. Use atomic conditional updates to claim work and record awards. The team page manages members, the board shows bids, reports and overrides, and the workspace provides the shared thread list.
