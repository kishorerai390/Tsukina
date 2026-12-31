"""Independent automod violation detectors."""

from __future__ import annotations

import re
import time
from collections import OrderedDict, defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass

_URL_OR_INVITE_RE = re.compile(
    r"(?:https?://\S+|(?:discord\.gg|discord\.com/invite)/[A-Za-z0-9-]+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AutomodConfig:
    """Per-guild automod thresholds and exemptions."""

    guild_id: int
    enabled: bool = False
    spam_threshold: int = 5
    spam_window_seconds: int = 10
    repeat_threshold: int = 3
    caps_ratio: float = 0.7
    caps_min_length: int = 10
    mentions_threshold: int = 5
    warning_threshold: int = 3
    exempt_roles: tuple[int, ...] = ()
    exempt_channels: tuple[int, ...] = ()


def normalize_content(content: str) -> str:
    """Normalize message content for repeat/spam comparison."""
    return " ".join(content.strip().lower().split())


class SpamDetector:
    """Sliding-window rate detector per (guild_id, user_id) with expired-key cleanup."""

    def __init__(self, *, max_keys: int = 4096) -> None:
        self._windows: dict[tuple[int, int], deque[float]] = defaultdict(deque)
        self._max_keys = max_keys

    def prune_expired(self, *, window_seconds: int, now: float | None = None) -> int:
        """Remove inactive (guild_id, user_id) entries whose timestamps have all expired."""
        ts = time.monotonic() if now is None else now
        expired = [
            key
            for key, bucket in self._windows.items()
            if not bucket or (ts - bucket[-1]) >= window_seconds
        ]
        for key in expired:
            del self._windows[key]
        return len(expired)

    def check(
        self,
        guild_id: int,
        user_id: int,
        *,
        threshold: int,
        window_seconds: int,
        now: float | None = None,
    ) -> bool:
        ts = time.monotonic() if now is None else now
        if len(self._windows) >= self._max_keys:
            self.prune_expired(window_seconds=window_seconds, now=ts)

        key = (guild_id, user_id)
        bucket = self._windows[key]
        while bucket and ts - bucket[0] >= window_seconds:
            bucket.popleft()
        bucket.append(ts)
        return len(bucket) >= threshold


class RepeatDetector:
    """Detects repeated identical normalized messages per (guild_id, user_id) with bounded LRU state."""

    def __init__(self, *, max_keys: int = 4096) -> None:
        self._history: OrderedDict[tuple[int, int], deque[str]] = OrderedDict()
        self._max_keys = max_keys

    def check(
        self,
        guild_id: int,
        user_id: int,
        content: str,
        *,
        threshold: int,
    ) -> bool:
        norm = normalize_content(content)
        if not norm:
            return False
        key = (guild_id, user_id)
        bucket = self._history.get(key)
        if bucket is None:
            if len(self._history) >= self._max_keys:
                self._history.popitem(last=False)
            bucket = deque(maxlen=10)
            self._history[key] = bucket
        else:
            self._history.move_to_end(key)

        bucket.append(norm)
        count = sum(1 for item in bucket if item == norm)
        return count >= threshold


class LinkDetector:
    """Detects URLs and Discord invite links."""

    @staticmethod
    def check(content: str) -> bool:
        if not content:
            return False
        return bool(_URL_OR_INVITE_RE.search(content))


class CapsDetector:
    """Detects excessive uppercase letters above ratio and minimum length."""

    @staticmethod
    def check(content: str, *, ratio: float, min_length: int) -> bool:
        letters = [ch for ch in content if ch.isalpha()]
        if len(letters) < min_length:
            return False
        upper = sum(1 for ch in letters if ch.isupper())
        return (upper / len(letters)) >= ratio


_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_MENTION_TOKEN_RE = re.compile(r"(\\*)<(?:@!?(\d+)|@&(\d+))>")


class MentionDetector:
    """Detects excessive user/role mentions in a single message."""

    @staticmethod
    def _strip_code(content: str) -> str:
        """Remove fenced code blocks and inline code spans before mention scanning."""
        cleaned = _FENCED_CODE_RE.sub(" ", content)
        return _INLINE_CODE_RE.sub(" ", cleaned)

    @staticmethod
    def count_mentions(
        content: str | None,
        unique_user_mentions: int = 0,
        unique_role_mentions: int = 0,
        *,
        user_mention_ids: Iterable[int] | None = None,
        role_mention_ids: Iterable[int] | None = None,
    ) -> int:
        allowed_users = set(user_mention_ids) if user_mention_ids is not None else None
        allowed_roles = set(role_mention_ids) if role_mention_ids is not None else None

        raw_user_count = 0
        raw_role_count = 0
        seen_users: set[int] = set()
        seen_roles: set[int] = set()

        cleaned = MentionDetector._strip_code(content or "")
        for match in _MENTION_TOKEN_RE.finditer(cleaned):
            backslashes, user_id_str, role_id_str = match.groups()
            # Odd number of leading backslashes escapes the mention token in Discord.
            if len(backslashes) % 2 == 1:
                continue
            if user_id_str is not None:
                uid = int(user_id_str)
                if allowed_users is None or uid in allowed_users:
                    raw_user_count += 1
                    seen_users.add(uid)
            elif role_id_str is not None:
                rid = int(role_id_str)
                if allowed_roles is None or rid in allowed_roles:
                    raw_role_count += 1
                    seen_roles.add(rid)

        if allowed_users is not None:
            user_total = raw_user_count + len(allowed_users - seen_users)
        else:
            user_total = max(max(0, unique_user_mentions), raw_user_count)

        if allowed_roles is not None:
            role_total = raw_role_count + len(allowed_roles - seen_roles)
        else:
            role_total = max(max(0, unique_role_mentions), raw_role_count)

        return user_total + role_total

    @staticmethod
    def check(mention_count: int, *, threshold: int) -> bool:
        return mention_count >= threshold


class WarningThresholdDetector:
    """Detects when active warnings meet or exceed the configured threshold."""

    @staticmethod
    def check(active_warnings: int, *, threshold: int) -> bool:
        return threshold > 0 and active_warnings >= threshold
