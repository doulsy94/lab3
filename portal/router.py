"""Cloud route state: pause after failures, single probe request after the pause."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

QUOTA_WORDS = ("quota", "insufficient", "billing", "credit", "token limit", "daily limit", "exceeded your")


def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    """Retry-After is either seconds or an HTTP date."""
    if not value:
        return None
    now = time.time() if now is None else now
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - now)
    except (TypeError, ValueError):
        return None


def looks_like_quota(body: object) -> bool:
    """Quota is classified by the documented error body, not by the status code alone."""
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict):
            text = " ".join(str(err.get(k, "")) for k in ("type", "code", "message"))
        else:
            text = str(err)
    else:
        text = str(body or "")
    text = text.lower()
    return any(w in text for w in QUOTA_WORDS)


@dataclass
class Failure:
    kind: str          # rate_limit | quota | server_error | timeout | network | bad_response | config
    pause: float       # seconds before the next probe
    status: int | None = None
    detail: str = ""


def classify_http(status: int, headers: dict, body: object, pauses: dict) -> Failure:
    retry = parse_retry_after(headers.get("retry-after"))
    if status == 429:
        if looks_like_quota(body):
            return Failure("quota", retry if retry is not None else pauses["quota"], status, "quota exhausted")
        return Failure("rate_limit", retry if retry is not None else pauses["rate_limit"], status, "429 rate limit")
    if status == 402 or (status in (401, 403) and looks_like_quota(body)):
        return Failure("quota", retry if retry is not None else pauses["quota"], status, "quota exhausted")
    if status in (401, 403, 404) or "model_not_found" in str(body):
        return Failure("config", pauses["config"], status, "bad key or unknown model: operator must fix config")
    if status >= 500:
        return Failure("server_error", pauses["error"], status, f"HTTP {status}")
    return Failure("bad_response", pauses["error"], status, f"unexpected HTTP {status}")


@dataclass
class CloudState:
    open_until: float = 0.0          # 0 = closed (normal), otherwise paused until this time
    reason: str = ""
    probe_in_flight: bool = False
    last_failure: dict = field(default_factory=dict)
    last_success: float = 0.0
    counters: dict = field(default_factory=lambda: {"cloud_ok": 0, "cloud_fail": 0, "probes": 0})
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def acquire(self) -> tuple[bool, str]:
        """Decide whether this request may try the cloud. Returns (allowed, why)."""
        async with self.lock:
            now = time.time()
            if self.open_until == 0:
                return True, "cloud_default"
            if now < self.open_until:
                return False, f"cloud_paused:{self.reason}:{int(self.open_until - now)}s_left"
            if self.probe_in_flight:
                return False, "cloud_probe_in_progress"
            self.probe_in_flight = True
            self.counters["probes"] += 1
            return True, "cloud_probe_after_pause"

    async def success(self) -> None:
        async with self.lock:
            self.open_until, self.reason, self.probe_in_flight = 0.0, "", False
            self.last_success = time.time()
            self.counters["cloud_ok"] += 1

    async def failure(self, f: Failure) -> None:
        async with self.lock:
            self.open_until = time.time() + max(1.0, f.pause)
            self.reason, self.probe_in_flight = f.kind, False
            self.last_failure = {"kind": f.kind, "status": f.status, "detail": f.detail, "at": time.time(), "pause_s": round(f.pause)}
            self.counters["cloud_fail"] += 1

    async def release_probe(self) -> None:
        """Probe was not actually sent (e.g. request cancelled)."""
        async with self.lock:
            self.probe_in_flight = False

    def snapshot(self) -> dict:
        now = time.time()
        state = "closed" if self.open_until == 0 else ("paused" if now < self.open_until else "probe_allowed")
        return {"state": state, "reason": self.reason or None,
                "seconds_left": max(0, int(self.open_until - now)) if self.open_until else 0,
                "probe_in_flight": self.probe_in_flight, "last_failure": self.last_failure or None,
                "last_success": self.last_success or None, "counters": self.counters}
