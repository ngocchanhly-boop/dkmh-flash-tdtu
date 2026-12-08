"""Synthetic CAPTCHA Challenge & Verification Lab for TDTU Sandbox Mode.

Ported cleanly (zero external dependencies) from the user's captcha-solver-lab:
  - Generates synthetic SVG CAPTCHA images (no Pillow required).
  - One-use challenges with 180s TTL verified server-side via secrets.compare_digest.
  - Sliding-window rate limiter (from security.py).
  - Used strictly for local Sandbox simulation and testing.
"""

from __future__ import annotations

import base64
import random
import secrets
import time
from collections import defaultdict, deque
from threading import Lock
from typing import Dict, Optional, Tuple


ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CHALLENGE_TTL_SECONDS = 180


class SlidingWindowRateLimiter:
    """Thread-safe sliding window rate limiter (adapted from captcha-solver-lab/security.py)."""

    def __init__(self, limit: int = 60, window_seconds: int = 60) -> None:
        self._limit = limit
        self._window = window_seconds
        self._hits: Dict[str, deque] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, client_key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits[client_key]
            while q and q[0] <= now - self._window:
                q.popleft()
            if len(q) >= self._limit:
                return False
            q.append(now)
            return True


def make_svg_captcha(length: int = 5) -> Tuple[str, str]:
    """Generate a synthetic CAPTCHA answer and a base64 SVG data URI (zero external deps)."""
    answer = "".join(secrets.choice(ALPHABET) for _ in range(length))
    rng = random.SystemRandom()

    width, height = 210, 68
    lines = []
    for _ in range(7):
        x1, y1 = rng.randint(0, width), rng.randint(0, height)
        x2, y2 = rng.randint(0, width), rng.randint(0, height)
        color = rng.choice(["#94a3b8", "#cbd5e1", "#fca5a5", "#93c5fd"])
        lines.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="1.5" opacity="0.75"/>')

    chars_svg = []
    for idx, ch in enumerate(answer):
        x = 22 + idx * 36 + rng.randint(-3, 3)
        y = 46 + rng.randint(-6, 6)
        rot = rng.randint(-18, 18)
        fill = rng.choice(["#0f2a52", "#c8102e", "#1e3a8a", "#7c2d12", "#14532d"])
        chars_svg.append(
            f'<text x="{x}" y="{y}" fill="{fill}" font-family="monospace, sans-serif" '
            f'font-size="30" font-weight="900" transform="rotate({rot} {x} {y})">{ch}</text>'
        )

    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
        f'<rect width="100%" height="100%" rx="8" fill="#f8fafc"/>'
        + "".join(lines)
        + "".join(chars_svg)
        + "</svg>"
    )
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return answer, f"data:image/svg+xml;base64,{b64}"


class SandboxChallengeStore:
    """In-memory one-use CAPTCHA challenge store with 180s expiry."""

    def __init__(self, ttl_seconds: int = CHALLENGE_TTL_SECONDS) -> None:
        self._lock = Lock()
        self._ttl = ttl_seconds
        self._store: Dict[str, Dict] = {}

    def _cleanup_locked(self, now: float) -> None:
        expired = [k for k, v in self._store.items() if now - v["created"] > self._ttl]
        for k in expired:
            self._store.pop(k, None)

    def create(self, section_id: str) -> Dict:
        now = time.time()
        answer, data_uri = make_svg_captcha()
        challenge_id = secrets.token_urlsafe(18)
        with self._lock:
            self._cleanup_locked(now)
            self._store[section_id] = {
                "challenge_id": challenge_id,
                "answer": answer,
                "created": now,
            }
        return {
            "challenge_id": challenge_id,
            "section_id": section_id,
            "needs_captcha": True,
            "captcha_image": data_uri,
            "needs_password": False,
            "expires_in_seconds": self._ttl,
        }

    def verify(self, section_id: str, user_answer: str) -> bool:
        now = time.time()
        with self._lock:
            self._cleanup_locked(now)
            item = self._store.pop(section_id, None)
        if not item or (now - item["created"]) > self._ttl:
            return False
        return secrets.compare_digest(item["answer"], (user_answer or "").strip().upper())

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
