from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path
from typing import IO

from app.config import get_settings

logger = logging.getLogger(__name__)

# Lazily create one ingress manager per process. Tests can replace it.
_wechat_poll_manager = None
_wecom_stream_manager = None
_feishu_process_manager = None
_dingtalk_stream_manager = None
_binding_lifecycle_locks: dict[str, threading.RLock] = {}
_binding_lifecycle_locks_guard = threading.Lock()
_connector_lock_file: IO[bytes] | None = None
_connector_lock_pid: int | None = None
_intake_sweep_thread: threading.Thread | None = None
_binding_adapter_scope: ContextVar[dict | None] = ContextVar("binding_adapter_scope", default=None)


def _acquire_connector_process_lock() -> bool:
    global _connector_lock_file, _connector_lock_pid
    current_pid = os.getpid()
    if _connector_lock_file is not None and _connector_lock_pid == current_pid:
        return True
    if _connector_lock_file is not None:
        # A forked worker cannot reuse its parent's locks or connection handles.
        _connector_lock_file.close()
        _connector_lock_file = None
        _connector_lock_pid = None
    from app.db import engine

    database_path = engine.url.database
    if engine.url.get_backend_name() != "sqlite" or not database_path or database_path == ":memory:":
        logger.error("Channel delivery requires a file-backed SQLite database to enforce a single outbox worker.")
        return False
    lock_path = Path(database_path).resolve().with_name(f"{Path(database_path).name}.connector.lock")
    handle = lock_path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            if handle.read(1) == b"":
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, OSError):
        handle.close()
        return False
    _connector_lock_file = handle
    _connector_lock_pid = current_pid
    return True


def _release_connector_process_lock() -> None:
    global _connector_lock_file, _connector_lock_pid
    handle = _connector_lock_file
    if handle is None:
        return
    if _connector_lock_pid != os.getpid():
        handle.close()
        _connector_lock_file = None
        _connector_lock_pid = None
        return
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()
        _connector_lock_file = None
        _connector_lock_pid = None


def get_wechat_poll_manager():
    global _wechat_poll_manager
    if _wechat_poll_manager is None:
        from app.channels.adapters.wechat import WeChatPollManager

        _wechat_poll_manager = WeChatPollManager()
    return _wechat_poll_manager


def get_wecom_stream_manager():
    global _wecom_stream_manager
    if _wecom_stream_manager is None:
        from app.channels.adapters.wecom import WeComStreamManager

        _wecom_stream_manager = WeComStreamManager()
    return _wecom_stream_manager


def get_feishu_process_manager():
    global _feishu_process_manager
    if _feishu_process_manager is None:
        from app.channels.feishu_manager import FeishuProcessManager

        _feishu_process_manager = FeishuProcessManager()
    return _feishu_process_manager


def get_dingtalk_stream_manager():
    global _dingtalk_stream_manager
    if _dingtalk_stream_manager is None:
        from app.channels.adapters.dingtalk import DingTalkStreamManager

        _dingtalk_stream_manager = DingTalkStreamManager()
    return _dingtalk_stream_manager


def channel_services_enabled() -> bool:
    # Only the combined server and the connector process run ingress.
    return get_settings().staffdeck_role in {"all", "connector"}


def channel_services_running() -> bool:
    return _connector_lock_file is not None and _connector_lock_pid == os.getpid()


def _ensure_adapters_registered() -> None:
    # Importing each adapter registers its channel.
    import app.channels.adapters.dingtalk  # noqa: F401
    import app.channels.adapters.feishu  # noqa: F401
    import app.channels.adapters.wechat  # noqa: F401
    import app.channels.adapters.wechat_kf  # noqa: F401
    import app.channels.adapters.wecom  # noqa: F401


def start_binding_ingress(channel: str, binding_id: str) -> None:
    """Start ingress for one binding through the registered adapter."""
    _ensure_adapters_registered()
    from app.channels.adapters.base import get_channel_adapter

    starter = getattr(get_channel_adapter(channel), "start_ingress", None)
    if callable(starter):
        starter(binding_id)


def stop_binding_ingress(channel: str, binding_id: str) -> None:
    _ensure_adapters_registered()
    from app.channels.adapters.base import get_channel_adapter

    stopper = getattr(get_channel_adapter(channel), "stop_ingress", None)
    if callable(stopper):
        stopper(binding_id)


def _binding_adapter(channel: str):
    scope = _binding_adapter_scope.get()
    if scope is not None and channel in scope:
        return scope[channel]
    _ensure_adapters_registered()
    from app.channels.adapters.base import get_channel_adapter

    adapter = get_channel_adapter(channel)
    if scope is not None:
        scope[channel] = adapter
    return adapter


@contextmanager
def binding_lifecycle_lock(binding_id: str):
    """Serialize configuration changes and deletion for a binding so ingress generations cannot overlap."""
    from staffdeck_harness.modules.registry import peek_registry

    with _binding_lifecycle_locks_guard:
        lock = _binding_lifecycle_locks.setdefault(binding_id, threading.RLock())
    with lock:
        registry = peek_registry()
        # Reconfiguration is admitted work too: assembly disposal must wait until
        # pause, drain, data update and resume have all used the same provider.
        with registry.turn_lease() if registry else nullcontext():
            token = _binding_adapter_scope.set({})
            try:
                yield
            finally:
                _binding_adapter_scope.reset(token)


def pause_binding_ingress(channel: str, binding_id: str) -> None:
    """Pause reconcile and stop the current producer/consumer."""
    _pause_binding(_binding_adapter(channel), binding_id)


def _pause_binding(adapter, binding_id: str) -> None:
    pause = getattr(adapter, "pause_binding", None)
    if callable(pause):
        pause(binding_id)
        return
    stop = getattr(adapter, "stop_ingress", None)
    if callable(stop):
        stop(binding_id)


def resume_binding_ingress(channel: str, binding_id: str, *, start: bool = True) -> None:
    """Resume reconciliation. With start=False, let the next reconciliation restore the previous configuration."""
    _resume_binding(_binding_adapter(channel), binding_id, start=start)


def _resume_binding(adapter, binding_id: str, *, start: bool) -> None:
    resume = getattr(adapter, "resume_binding", None)
    if callable(resume):
        resume(binding_id, start=start)
        return
    if start:
        starter = getattr(adapter, "start_ingress", None)
        if callable(starter):
            starter(binding_id)


def wait_binding_ingress_stopped(channel: str, binding_id: str, timeout_seconds: float = 5.0) -> bool:
    """Wait for the old ingress thread to exit before updating credentials."""
    return _wait_binding_stopped(_binding_adapter(channel), binding_id, timeout_seconds)


def _wait_binding_stopped(adapter, binding_id: str, timeout_seconds: float) -> bool:
    wait = getattr(adapter, "wait_binding_stopped", None)
    # A stop request is not confirmation. Unsupported adapters fail closed before
    # credentials/configuration are changed or a new producer is started.
    return callable(wait) and wait(binding_id, timeout_seconds) is True


def restart_binding_ingress(channel: str, binding_id: str, *, wait_seconds: float = 5.0) -> bool:
    """Restart ingress only after the previous generation has fully stopped."""
    adapter = _binding_adapter(channel)
    _pause_binding(adapter, binding_id)
    stopped = _wait_binding_stopped(adapter, binding_id, wait_seconds)
    _resume_binding(adapter, binding_id, start=stopped)
    return stopped


def start_channel_services() -> None:
    global _intake_sweep_thread
    if not channel_services_enabled():
        logger.info("Channel service disabled for staffdeck_role=%s", get_settings().staffdeck_role)
        return
    if not _acquire_connector_process_lock():
        raise RuntimeError("Another connector is running. Only one connector is allowed per database.")
    try:
        _ensure_adapters_registered()
        from app.channels.service_intake import (
            start_staged_inbound_daemon,
            sweep_stale_inbound_events,
        )
        from app.channels.service_outbox import start_delivery_daemon

        get_wechat_poll_manager().start()
        get_wecom_stream_manager().start()
        get_feishu_process_manager().start()
        get_dingtalk_stream_manager().start()
        start_delivery_daemon()
        start_staged_inbound_daemon()
        # Recover abandoned inbound events once at startup on a separate thread.
        _intake_sweep_thread = threading.Thread(
            target=sweep_stale_inbound_events,
            name="staffdeck-channel-intake-sweep",
            daemon=True,
        )
        _intake_sweep_thread.start()
    except Exception:
        stop_channel_services()
        raise


def stop_channel_services(timeout_seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    from app.channels.service_intake import stop_staged_inbound_daemon
    from app.channels.service_outbox import stop_delivery_daemon

    intake_stopped = stop_staged_inbound_daemon(
        timeout_seconds=max(0.0, deadline - time.monotonic())
    )

    outbox_stopped = stop_delivery_daemon(
        timeout_seconds=max(0.0, deadline - time.monotonic())
    )
    poll_manager = _wechat_poll_manager
    wechat_stopped = poll_manager is None or poll_manager.stop(
        timeout_seconds=max(0.0, deadline - time.monotonic())
    )
    stream_manager = _wecom_stream_manager
    wecom_stopped = stream_manager is None or stream_manager.stop(
        timeout_seconds=max(0.0, deadline - time.monotonic())
    )
    feishu_manager = _feishu_process_manager
    feishu_stopped = feishu_manager is None or feishu_manager.stop(
        timeout_seconds=max(0.0, deadline - time.monotonic())
    )
    dingtalk_manager = _dingtalk_stream_manager
    dingtalk_stopped = dingtalk_manager is None or dingtalk_manager.stop(
        timeout_seconds=max(0.0, deadline - time.monotonic())
    )
    sweep_thread = _intake_sweep_thread
    if sweep_thread and sweep_thread.is_alive():
        sweep_thread.join(timeout=max(0.0, deadline - time.monotonic()))
    sweep_stopped = not (sweep_thread and sweep_thread.is_alive())
    stopped = (
        intake_stopped
        and outbox_stopped
        and wechat_stopped
        and wecom_stopped
        and feishu_stopped
        and dingtalk_stopped
        and sweep_stopped
    )
    if stopped:
        _release_connector_process_lock()
    else:
        logger.error("A channel thread missed the shutdown deadline. Keeping the connector lock until process exit.")
    return stopped
