"""Watchdog that unloads ComfyUI models after a period of inactivity.

Polls ComfyUI's public HTTP API (/queue and /history?max_items=1) and calls
POST /free once the queue has been continuously idle for IDLE_UNLOAD_SECONDS.
Uses only the Python standard library so it can run in a minimal container.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [idle-unloader] %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stdout,
)
log = logging.getLogger("idle-unloader")


@dataclass
class IdleTracker:
    """Tracks ComfyUI activity and decides when to trigger POST /free."""

    idle_seconds: float
    last_activity: float
    last_seen_prompt_id: str | None = None
    unloaded: bool = False
    initialized: bool = False

    def observe(self, *, busy: bool, latest_prompt_id: str | None, now: float) -> bool:
        """Record a poll result and return True when an unload should run."""
        if not self.initialized:
            self.initialized = True
            self.last_seen_prompt_id = latest_prompt_id
            if busy:
                self.last_activity = now
                self.unloaded = False
                return False

        if busy:
            self.last_activity = now
            self.unloaded = False
            if latest_prompt_id is not None:
                self.last_seen_prompt_id = latest_prompt_id
            return False

        # Detect short jobs that started and finished between two polls.
        if latest_prompt_id != self.last_seen_prompt_id:
            self.last_seen_prompt_id = latest_prompt_id
            self.last_activity = now
            self.unloaded = False
            return False

        if self.unloaded:
            return False

        return (now - self.last_activity) >= self.idle_seconds

    def mark_unloaded(self) -> None:
        self.unloaded = True


class ComfyUIClient:
    """Minimal HTTP client for ComfyUI's public queue, history, and free APIs."""

    def __init__(self, base_url: str, timeout: float = 5.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request_json(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> Any:
        data = None
        headers: dict[str, str] = {}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            body = resp.read()
            if not body:
                return None
            return json.loads(body.decode("utf-8"))

    def is_busy(self) -> bool:
        queue = self._request_json("/queue")
        running = queue.get("queue_running") or []
        pending = queue.get("queue_pending") or []
        return bool(running or pending)

    def latest_prompt_id(self) -> str | None:
        history = self._request_json("/history?max_items=1")
        if isinstance(history, dict) and history:
            return next(iter(history.keys()))
        return None

    def free_memory(self) -> None:
        self._request_json(
            "/free",
            method="POST",
            payload={"unload_models": True, "free_memory": True},
        )


def poll_once(
    client: ComfyUIClient,
    tracker: IdleTracker,
    *,
    now: float,
) -> bool:
    """Run one poll cycle. Returns True if POST /free succeeded."""
    busy = client.is_busy()
    latest_id = client.latest_prompt_id()

    if tracker.observe(busy=busy, latest_prompt_id=latest_id, now=now):
        idle_for = int(now - tracker.last_activity)
        log.info("ComfyUI idle for %ds; unloading models via POST /free", idle_for)
        client.free_memory()
        tracker.mark_unloaded()
        log.info("Models unloaded and cache cleared")
        return True
    return False


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return float(raw)


def main(
    *,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    comfyui_url = os.environ.get("COMFYUI_URL", "http://comfyui:8188").strip()
    idle_seconds = _env_float("IDLE_UNLOAD_SECONDS", 600.0)
    check_interval = max(1.0, _env_float("IDLE_CHECK_INTERVAL", 15.0))
    request_timeout = max(1.0, _env_float("REQUEST_TIMEOUT", 5.0))

    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame: Any) -> None:
        log.info("Received signal %s, shutting down", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    if idle_seconds <= 0:
        log.info("IDLE_UNLOAD_SECONDS=%s; auto-unload disabled, standing by", idle_seconds)
        stop_event.wait()
        return 0

    client = ComfyUIClient(comfyui_url, timeout=request_timeout)
    tracker = IdleTracker(idle_seconds=idle_seconds, last_activity=clock())

    log.info(
        "Started watchdog for %s (idle=%gs, interval=%gs)",
        client.base_url,
        idle_seconds,
        check_interval,
    )

    unreachable = False
    while not stop_event.is_set():
        try:
            poll_once(client, tracker, now=clock())
            if unreachable:
                log.info("Reconnected to ComfyUI at %s", client.base_url)
                unreachable = False
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            if not unreachable:
                log.warning("ComfyUI unreachable (%s); will retry silently", exc)
                unreachable = True
        stop_event.wait(check_interval)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
