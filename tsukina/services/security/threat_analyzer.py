"""Risk scoring, severity classification, and audit-log attribution confidence."""

from __future__ import annotations

import math
from dataclasses import dataclass

_SEVERITY_WEIGHTS: dict[str, int] = {
    "low": 20,
    "medium": 45,
    "high": 75,
    "critical": 95,
}


def _safe_confidence(value: object) -> float:
    """Clamp confidence to [0.0, 1.0], failing closed to 0.0 on invalid or non-finite inputs."""
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(num):
        return 0.0
    return max(0.0, min(1.0, num))


@dataclass(frozen=True)
class ThreatAssessment:
    """Normalized risk assessment emitted by ThreatAnalyzer."""

    module: str
    score: int
    severity: str
    confidence: float
    recommended_action: str
    reasons: tuple[str, ...] = ()


class ThreatAnalyzer:
    """Computes bounded risk scores and conservative action recommendations."""

    @staticmethod
    def score_to_severity(score: int) -> str:
        if score >= 85:
            return "critical"
        if score >= 65:
            return "high"
        if score >= 35:
            return "medium"
        return "low"

    @staticmethod
    def attribution_confidence(
        *,
        audit_entry_age_seconds: float | None,
        exact_target_match: bool,
    ) -> float:
        """Estimate confidence that an audit-log entry caused the observed event."""
        if audit_entry_age_seconds is None:
            return 0.0
        try:
            age = float(audit_entry_age_seconds)
        except (TypeError, ValueError):
            return 0.0
        if not math.isfinite(age) or age < 0:
            return 0.0
        base = 0.9 if exact_target_match else 0.5
        if age <= 3.0:
            return base
        if age <= 10.0:
            return round(base * 0.85, 2)
        if age <= 30.0:
            return round(base * 0.6, 2)
        return round(base * 0.3, 2)

    def assess(
        self,
        *,
        module: str,
        base_severity: str,
        confidence: float,
        burst_count: int = 1,
        threshold: int = 1,
        reasons: tuple[str, ...] = (),
    ) -> ThreatAssessment:
        norm_sev = str(base_severity or "").strip().lower()
        unknown_severity = norm_sev not in _SEVERITY_WEIGHTS
        base = _SEVERITY_WEIGHTS.get(norm_sev, 0)

        try:
            safe_burst = max(0, int(burst_count))
        except (TypeError, ValueError):
            safe_burst = 0
        try:
            safe_threshold = max(1, int(threshold))
        except (TypeError, ValueError):
            safe_threshold = 1

        ratio_bonus = 0 if unknown_severity else min(20, max(0, (safe_burst - safe_threshold) * 5))
        clamped_conf = _safe_confidence(confidence)
        score = max(0, min(100, base + ratio_bonus))
        severity = self.score_to_severity(score)

        # Fail safe: unknown severities or low attribution confidence never auto-punish.
        if unknown_severity or clamped_conf < 0.6:
            action = "log"
        elif severity == "critical":
            action = "ban"
        elif severity == "high":
            action = "kick"
        elif severity == "medium":
            action = "timeout"
        else:
            action = "warn"

        safe_reasons = reasons if not unknown_severity else (*reasons, f"unknown_severity:{norm_sev}")
        return ThreatAssessment(
            module=module,
            score=score,
            severity=severity,
            confidence=clamped_conf,
            recommended_action=action,
            reasons=safe_reasons,
        )
