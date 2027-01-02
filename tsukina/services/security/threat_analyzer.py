"""Risk scoring, severity classification, and audit-log attribution confidence."""

from __future__ import annotations

from dataclasses import dataclass

_SEVERITY_WEIGHTS: dict[str, int] = {
    "low": 20,
    "medium": 45,
    "high": 75,
    "critical": 95,
}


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
        if audit_entry_age_seconds is None or audit_entry_age_seconds < 0:
            return 0.0
        base = 0.9 if exact_target_match else 0.5
        if audit_entry_age_seconds <= 3.0:
            return base
        if audit_entry_age_seconds <= 10.0:
            return round(base * 0.85, 2)
        if audit_entry_age_seconds <= 30.0:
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
        base = _SEVERITY_WEIGHTS.get(base_severity.lower(), 45)
        ratio_bonus = min(20, max(0, (burst_count - threshold) * 5))
        clamped_conf = max(0.0, min(1.0, float(confidence)))
        score = max(0, min(100, base + ratio_bonus))
        severity = self.score_to_severity(score)

        # Conservative action selection: never auto-punish on low attribution confidence.
        if clamped_conf < 0.6:
            action = "log"
        elif severity == "critical":
            action = "ban"
        elif severity == "high":
            action = "kick"
        elif severity == "medium":
            action = "timeout"
        else:
            action = "warn"

        return ThreatAssessment(
            module=module,
            score=score,
            severity=severity,
            confidence=clamped_conf,
            recommended_action=action,
            reasons=reasons,
        )
