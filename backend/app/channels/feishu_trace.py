from __future__ import annotations

import logging
import queue
import threading
import time
from datetime import UTC, datetime
from typing import Any

from app.config import get_settings
from app.db.models import ChannelBinding

logger = logging.getLogger(__name__)

# Minimum delay between Feishu card updates, in seconds.
_MIN_UPDATE_INTERVAL = 1.0
# Keep the most recent steps when the card exceeds this limit.
_MAX_LINES = 60

# Compact SOP cards replace intermediate steps with a single animated status until the workflow pauses or ends.
_SOP_FLIP_FRAMES = ("📖", "📗", "📘", "📙", "📕")
# Synthetic status row added at render time.
_SOP_PROGRESS_LINE_ID = "__sop_compact_progress__"


class _SinkEvent:
    """Supply the event attributes needed by the shared trace renderer."""

    __slots__ = ("created_at", "event_type", "id", "payload_json")

    def __init__(self, event_type: str, payload: dict[str, Any]) -> None:
        self.event_type = event_type
        self.payload_json = payload
        self.id = str(payload.get("turn_id") or payload.get("user_message_id") or "")
        self.created_at = datetime.now(tz=UTC)


def _load_skill_trace_names(
    db, tenant_id: str
) -> tuple[dict[str, str], dict[str, dict[str, str]], dict[str, str]]:
    # Runtime's composition event supplies the names for this exact execution.
    # A channel must not scan an unrelated local or enterprise resource catalog.
    return {}, {}, {}


def _load_tool_display_names(db, tenant_id: str) -> dict[str, str]:
    return {}


class FeishuTraceStreamer:
    """Queue Feishu card creation and updates on a worker so provider latency cannot block the conversation."""

    def __init__(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        turn_id: str,
        *,
        adapter: Any | None = None,
        skill_names: dict[str, str] | None = None,
        step_names: dict[str, dict[str, str]] | None = None,
        tool_names: dict[str, str] | None = None,
        db=None,
        min_update_interval: float = _MIN_UPDATE_INTERVAL,
        compact_sop: bool | None = None,
    ) -> None:
        self._binding = binding
        self._target = dict(target or {})
        self._turn_id = str(turn_id or "").strip()
        self._adapter = adapter
        self._skill_names = dict(skill_names or {})
        self._step_names = dict(step_names or {})
        self._tool_names = dict(tool_names or {})
        self._db = db
        self._min_update_interval = max(0.1, float(min_update_interval))
        self._message_id: str | None = None
        self._lines: list[dict] = []
        self._skill_hint: str | None = None
        self._names_loaded = False
        self._lock = threading.Lock()
        self._last_update_at = 0.0
        self._dirty = False
        self._finished = False
        self._started = False
        self._final_state: str | None = None
        self._draining = False
        self._card_created = False
        # A binding may override the global compact display setting.
        self._compact_sop = self._resolve_compact_sop(compact_sop)
        # Guard the SOP state shared by the turn and card worker with the same lock.
        self._sop_started = False
        self._sop_finished = False
        self._sop_paused = False
        # Only the worker advances the animation frame.
        self._animation_frame = 0

        self._task_queue: queue.Queue[_Task | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._worker_started = False

    def _resolve_compact_sop(self, compact_sop: bool | None) -> bool:
        if compact_sop is not None:
            return bool(compact_sop)
        config = self._binding.config_json if isinstance(self._binding.config_json, dict) else {}
        if config.get("compact_trace") is False:
            return False
        return bool(get_settings().channel_feishu_trace_compact_sop)


    def _start_worker(self) -> None:
        if self._worker_started:
            return
        self._worker_started = True
        self._worker = threading.Thread(
            target=self._worker_loop, name="feishu-trace-worker", daemon=True
        )
        self._worker.start()

    def _worker_loop(self) -> None:
        while True:
            try:
                task = self._task_queue.get(timeout=0.05)
            except queue.Empty:
                # Exit when the queue has drained after finish or abort.
                if self._draining and self._task_queue.empty():
                    return
                # Update the compact status during idle periods.
                if self._should_animate():
                    self._enqueue_animation_tick()
                continue
            if task is None:
                return
            try:
                task.execute(self)
            except Exception:
                logger.exception(
                    "Feishu progress worker failed binding=%s turn=%s",
                    self._binding.id,
                    self._turn_id,
                )
            # Recheck the drain flag after each task.
            if self._draining and self._task_queue.empty():
                return

    def _stop_worker(self, *, timeout: float = 0.0) -> None:
        """Signal the worker to finish queued updates before exiting."""
        if not self._worker_started or self._worker is None:
            return
        self._draining = True
        if timeout > 0:
            self._worker.join(timeout=timeout)
            self._worker_started = False
            self._worker = None

    # ---- adapter / skill names ----

    def _ensure_adapter(self):
        if self._adapter is not None:
            return self._adapter
        from app.channels.adapters.base import get_channel_adapter

        self._adapter = get_channel_adapter("feishu")
        return self._adapter

    def _ensure_skill_names(self) -> dict[str, str]:
        self._ensure_trace_names()
        return self._skill_names

    def _ensure_step_names(self) -> dict[str, dict[str, str]]:
        self._ensure_trace_names()
        return self._step_names

    def _ensure_tool_names(self) -> dict[str, str]:
        self._ensure_trace_names()
        return self._tool_names

    def _ensure_trace_names(self) -> None:
        if self._db is None or self._names_loaded:
            return
        try:
            skill_names, step_names, tool_names = _load_skill_trace_names(
                self._db, self._binding.tenant_id
            )
        except Exception:
            logger.exception("Could not load skill names for Feishu progress updates tenant=%s", self._binding.tenant_id)
            return
        self._names_loaded = True
        if not self._skill_names:
            self._skill_names = skill_names
        if not self._step_names:
            self._step_names = step_names
        if not self._tool_names:
            self._tool_names = tool_names

    # ---- Life cycle ----

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._start_worker()
        self._task_queue.put(_CreateCardTask())

    def on_event(self, event_type: str, payload: dict[str, Any]) -> None:
        if self._finished:
            return
        try:
            self._ingest_event(event_type, payload)
            self._maybe_enqueue_patch()
        except Exception:
            logger.exception(
                "Could not process Feishu progress event binding=%s turn=%s event=%s",
                self._binding.id,
                self._turn_id,
                event_type,
            )

    def finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        self._final_state = "completed"
        with self._lock:
            for line in self._lines:
                if line.get("state") == "running":
                    line["state"] = "completed"
        if self._message_id:
            self._task_queue.put(_PatchCardTask(state="completed", force=True))
        # Let the worker drain asynchronously. Card creation also checks the final state to handle short turns.
        self._stop_worker()

    def abort(self, reason: str | None = None) -> None:
        if self._finished:
            return
        self._finished = True
        self._final_state = "failed"
        with self._lock:
            for line in self._lines:
                if line.get("state") == "running":
                    line["state"] = "failed"
        if self._message_id:
            self._task_queue.put(_PatchCardTask(state="failed", force=True))
        self._stop_worker()
        logger.info(
            "Feishu progress stream stopped binding=%s turn=%s reason=%s",
            self._binding.id,
            self._turn_id,
            reason,
        )

    # ---- Event Handling ----

    def _ingest_event(self, event_type: str, payload: dict[str, Any]) -> None:
        if event_type == "router_decision_created":
            target_skill_id = str(payload.get("target_skill_id") or "").strip()
            if target_skill_id:
                self._skill_hint = target_skill_id

        from app.api.chat import _event_trace_lines

        sink_event = _SinkEvent(event_type, payload)
        lines = _event_trace_lines(
            sink_event,
            self._ensure_skill_names(),
            self._skill_hint,
            self._ensure_step_names(),
            self._ensure_tool_names(),
        )
        if not lines:
            skill_context = _skill_context_from_payload(event_type, payload, self._skill_hint)
            if skill_context:
                self._skill_hint = skill_context
            return
        with self._lock:
            if not self._sop_started and _sop_activation_event(event_type, payload):
                self._sop_started = True
            # Pause while awaiting input and resume on a new frame or workflow transition.
            pause_update = _sop_pause_update(event_type, payload)
            if pause_update is not None:
                self._sop_paused = pause_update
            # Keep intermediate steps for later display but hide them while the compact status is active.
            hide = self._compact_sop and self._sop_started and not self._sop_finished
            if event_type == "skill_completed":
                self._sop_finished = True
                self._sop_paused = False
            for line in lines:
                if hide and _sop_line_hidden(event_type, payload, line):
                    line = {**line, "hidden": True}
                _upsert_line(self._lines, line)
            if len(self._lines) > _MAX_LINES:
                self._lines = self._lines[-_MAX_LINES:]
            self._dirty = True

        skill_context = _skill_context_from_payload(event_type, payload, self._skill_hint)
        if skill_context:
            self._skill_hint = skill_context

    def _maybe_enqueue_patch(self) -> None:
        if not self._message_id:
            return
        with self._lock:
            if not self._dirty:
                return
            now = time.monotonic()
            if (now - self._last_update_at) < self._min_update_interval:
                return
            self._dirty = False
            self._last_update_at = now
            lines_snapshot = list(self._lines)
        self._task_queue.put(_PatchCardTask(lines=lines_snapshot, state="running", force=False))

    # Card operations run on the worker thread.

    def _do_create_card(self) -> None:
        try:
            adapter = self._ensure_adapter()
            card = self._render_card(state="running")
            idempotency_key = f"feishu-trace:{self._binding.id}:{self._turn_id}"
            self._message_id = adapter.create_card(
                self._binding, self._target, card, idempotency_key=idempotency_key
            )
        except Exception:
            logger.exception(
                "Failed to create Feishu progress card binding=%s turn=%s", self._binding.id, self._turn_id
            )
            self._message_id = None
        finally:
            self._card_created = True
        # Render events that accumulated while creating the card.
        if self._message_id:
            if self._final_state is not None:
                # Send the final status immediately if the turn has already ended.
                with self._lock:
                    lines_snapshot = list(self._lines)
                self._task_queue.put(
                    _PatchCardTask(lines=lines_snapshot, state=self._final_state, force=True)
                )
            else:
                with self._lock:
                    if self._dirty and self._lines:
                        self._dirty = False
                        self._last_update_at = time.monotonic()
                        lines_snapshot = list(self._lines)
                    else:
                        lines_snapshot = None
                if lines_snapshot is not None:
                    self._task_queue.put(
                        _PatchCardTask(lines=lines_snapshot, state="running", force=False)
                    )

    def _do_patch_card(self, lines: list[dict] | None, *, state: str, force: bool) -> None:
        if not self._message_id:
            return
        try:
            adapter = self._ensure_adapter()
            if lines is None:
                with self._lock:
                    lines = list(self._lines)
            card = self._render_card(lines=lines, state=state)
            adapter.update_card(self._binding, self._message_id, card)
        except Exception:
            logger.exception(
                "Failed to update Feishu progress card binding=%s message_id=%s",
                self._binding.id,
                self._message_id,
            )

    # Compact SOP progress

    def _should_animate(self) -> bool:
        """Check whether a running workflow needs another animation frame."""
        return (
            self._compact_sop
            and self._sop_started
            and not self._sop_finished
            and not self._sop_paused
            and not self._finished
            and self._message_id is not None
        )

    def _enqueue_animation_tick(self) -> None:
        """Queue an update to advance the status indicator."""
        now = time.monotonic()
        with self._lock:
            if (now - self._last_update_at) < self._min_update_interval:
                return
            self._last_update_at = now
        self._animation_frame += 1
        self._task_queue.put(_PatchCardTask(state="running", force=False))

    def _compact_lines(self, lines: list[dict]) -> list[dict]:
        """Add a single progress, pause or completion row to the visible steps."""
        visible = [line for line in lines if not line.get("hidden")]
        if self._final_state == "failed":
            visible.append(
                {"id": _SOP_PROGRESS_LINE_ID, "text": "Workflow failed", "state": "failed"}
            )
        elif self._sop_finished:
            visible.append(
                {"id": _SOP_PROGRESS_LINE_ID, "text": "Processing complete", "state": "completed"}
            )
        elif self._sop_paused:
            # A paused workflow can resume after the user provides the missing information.
            visible.append(
                {
                    "id": _SOP_PROGRESS_LINE_ID,
                    "text": "📖 Workflow paused",
                    "detail": "Provide the missing information to continue.",
                    "state": "",
                }
            )
        elif self._final_state == "completed":
            visible.append(
                {"id": _SOP_PROGRESS_LINE_ID, "text": "Processing complete", "state": "completed"}
            )
        else:
            icon = _SOP_FLIP_FRAMES[self._animation_frame % len(_SOP_FLIP_FRAMES)]
            visible.append(
                {"id": _SOP_PROGRESS_LINE_ID, "text": f"{icon} Running workflow", "state": ""}
            )
        return visible

    # ---- Card Render ----

    def _render_card(
        self,
        *,
        lines: list[dict] | None = None,
        state: str = "running",
    ) -> dict[str, Any]:
        header_title = "Thinking…"
        header_template = "blue"
        if state == "completed":
            header_title = "Processing complete"
            header_template = "green"
        elif state == "failed":
            header_title = "Execution failed"
            header_template = "red"

        elements: list[dict[str, Any]] = []
        display_lines = lines if lines is not None else []
        if self._compact_sop and self._sop_started:
            display_lines = self._compact_lines(display_lines)
        for line in display_lines:
            elements.append(_line_to_card_element(line))
        if not display_lines:
            elements.append({"tag": "div", "text": {"tag": "plain_text", "content": "Waiting for the first step…"}})

        return {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": header_title},
                "template": header_template,
            },
            "elements": elements,
        }


# Background updates


class _Task:
    """A unit of work for the card update thread."""

    def execute(self, streamer: FeishuTraceStreamer) -> None:
        raise NotImplementedError


class _CreateCardTask(_Task):
    def execute(self, streamer: FeishuTraceStreamer) -> None:
        streamer._do_create_card()


class _PatchCardTask(_Task):
    __slots__ = ("force", "lines", "state")

    def __init__(self, *, lines: list[dict] | None = None, state: str = "running", force: bool = False) -> None:
        self.lines = lines
        self.state = state
        self.force = force

    def execute(self, streamer: FeishuTraceStreamer) -> None:
        streamer._do_patch_card(self.lines, state=self.state, force=self.force)


def _line_to_card_element(line: dict) -> dict[str, Any]:
    text = str(line.get("text") or "").strip()
    detail = str(line.get("detail") or "").strip()
    state = str(line.get("state") or "").strip()
    icon = _state_icon(state)
    content_parts = [f"{icon} {text}" if icon else text]
    if detail:
        content_parts.append(detail)
    content = "\n".join(part for part in content_parts if part)
    return {"tag": "div", "text": {"tag": "lark_md", "content": content}}


def _state_icon(state: str) -> str:
    if state == "completed":
        return "✅"
    if state == "failed":
        return "❌"
    if state == "running":
        return "⏳"
    return ""


def _upsert_line(lines: list[dict], line: dict) -> None:
    line_id = str(line.get("id") or "").strip()
    if line_id:
        for index, existing in enumerate(lines):
            if str(existing.get("id") or "") == line_id:
                lines[index] = {**existing, **line}
                return
    lines.append(line)


def _skill_context_from_payload(
    event_type: str,
    payload: dict[str, Any],
    skill_hint: str | None,
) -> str | None:
    if event_type in {"skill_started", "skill_resumed", "skill_step_changed"}:
        to_skill_id = str(payload.get("to_skill_id") or "").strip()
        from_skill_id = str(payload.get("from_skill_id") or "").strip()
        return to_skill_id or from_skill_id or skill_hint or None
    return None


def _sop_activation_event(event_type: str, payload: dict[str, Any]) -> bool:
    """Return whether this turn has entered an SOP."""
    if event_type in {"skill_started", "skill_resumed"}:
        return True
    if event_type == "task_frame_started":
        return str(payload.get("kind") or "").strip() == "sop"
    if event_type == "skill_state":
        decision = str(payload.get("runtimeDecision") or "").strip()
        return decision in {"start_skill", "start_new_task"}
    if event_type == "router_decision_created":
        return bool(str(payload.get("target_skill_id") or "").strip())
    return False


def _sop_pause_update(event_type: str, payload: dict[str, Any]) -> bool | None:
    """Return True to pause, False to resume and None to keep the current state."""
    if event_type == "task_frame_finished":
        return str(payload.get("status") or "").strip() == "awaiting_user"
    if event_type == "skill_state":
        states = [
            str(entry.get("state") or "").strip()
            for entry in payload.get("currentSkills") or []
            if isinstance(entry, dict)
        ]
        if "suspended" in states:
            return True
        if "active" in states:
            return False
        return None
    if event_type in {"skill_started", "skill_resumed", "skill_step_changed", "task_frame_started"}:
        return False
    return None


def _sop_line_hidden(event_type: str, payload: dict[str, Any], line: dict) -> bool:
    """Decide which intermediate steps the compact view should hide."""
    if str(line.get("state") or "") == "failed":
        return False
    return event_type not in {"router_decision_created", "general_skill_intent_checked"}


def is_feishu_trace_enabled(binding: ChannelBinding | None) -> bool:
    if not binding or binding.channel != "feishu":
        return False
    if not get_settings().channel_feishu_trace_enabled:
        return False
    config = binding.config_json or {}
    return not (isinstance(config, dict) and config.get("trace_enabled") is False)
