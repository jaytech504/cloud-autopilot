import hashlib
import json
import uuid
from datetime import datetime
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update

from backend.agents.base import BaseAgent
from backend.db.models import AgentName, Incident, IncidentPattern, Finding


class MemoryAgent(BaseAgent):
    """
    The Memory Agent gives the system intelligence that accumulates over time.

    Two core jobs:
    1. RECALL — before investigating an incident, surface similar past incidents
       and what resolved them. Gives the Root Cause Agent a head start.
    2. STORE — after an incident resolves, extract a pattern fingerprint and
       update the pattern library.

    The fingerprint is a hash of: service + signal type + top error keywords.
    This allows fuzzy matching without requiring exact signal equality.
    """

    name = AgentName.MEMORY
    system_prompt = "You are the Memory Agent."   # Not used in LLM loop — this agent is purely algorithmic

    def __init__(self, db_session: AsyncSession):
        super().__init__(db_session)

    # ── Recall ───────────────────────────────────────────────────────────────

    async def recall(self, service: str, raw_signal: dict) -> dict:
        """
        Called by the orchestrator before Root Cause Analysis begins.
        Returns similar past incidents and their resolution context.
        """
        fingerprint = self._compute_fingerprint(service, raw_signal)
        similar = await self._find_similar_patterns(fingerprint, service)

        context = {
            "similar_patterns": [],
            "recommended_actions": [],
        }

        for pattern in similar:
            context["similar_patterns"].append({
                "description": pattern.description,
                "typical_root_cause": pattern.typical_root_cause,
                "successful_remediation": pattern.successful_remediation,
                "occurrence_count": pattern.occurrence_count,
                "avg_resolution_minutes": pattern.avg_resolution_minutes,
                "last_seen": pattern.last_seen.isoformat(),
            })
            if pattern.successful_remediation:
                context["recommended_actions"].append(pattern.successful_remediation)

        if similar:
            logger.info(f"[Memory] Found {len(similar)} similar patterns for {service}")
            from backend.core.websocket_manager import ws_manager
            await ws_manager.broadcast("memory_recall", {
                "service": service,
                "patterns_found": len(similar),
                "top_match": context["similar_patterns"][0] if context["similar_patterns"] else None,
            })

        return context

    # ── Store ────────────────────────────────────────────────────────────────

    async def store(self, incident_id: str):
        """
        Called after an incident is resolved. Extracts a pattern and
        updates or creates an entry in incident_patterns.
        """
        incident = await self._get_incident(incident_id)
        if not incident or not incident.raw_signal:
            return

        root_cause_finding = await self._get_finding(incident_id, AgentName.ROOT_CAUSE)
        remediation_summary = await self._get_remediation_summary(incident_id)

        fingerprint = self._compute_fingerprint(incident.service, incident.raw_signal)
        existing = await self._find_exact_pattern(fingerprint)

        resolution_minutes = None
        if incident.resolved_at and incident.created_at:
            delta = incident.resolved_at - incident.created_at
            resolution_minutes = delta.total_seconds() / 60

        if existing:
            # Update existing pattern
            await self.db.execute(
                update(IncidentPattern)
                .where(IncidentPattern.id == existing.id)
                .values(
                    occurrence_count=IncidentPattern.occurrence_count + 1,
                    last_seen=datetime.utcnow(),
                    avg_resolution_minutes=self._rolling_avg(
                        existing.avg_resolution_minutes,
                        existing.occurrence_count,
                        resolution_minutes,
                    ),
                    successful_remediation=remediation_summary or existing.successful_remediation,
                    example_incident_ids=json.dumps(
                        (json.loads(existing.example_incident_ids or "[]") + [incident_id])[-5:]
                    ),
                )
            )
            logger.info(f"[Memory] Updated pattern {fingerprint[:8]}... (seen {existing.occurrence_count + 1}x)")
        else:
            # Create new pattern
            pattern = IncidentPattern(
                id=str(uuid.uuid4()),
                fingerprint=fingerprint,
                description=f"{incident.service}: {incident.title}",
                service_hint=incident.service,
                typical_root_cause=root_cause_finding.summary if root_cause_finding else None,
                successful_remediation=remediation_summary,
                occurrence_count=1,
                avg_resolution_minutes=resolution_minutes,
                example_incident_ids=json.dumps([incident_id]),
            )
            self.db.add(pattern)
            logger.info(f"[Memory] New pattern stored: {fingerprint[:8]}...")

        await self.db.flush()

    # ── Fingerprinting ───────────────────────────────────────────────────────

    def _compute_fingerprint(self, service: str, raw_signal: dict) -> str:
        """
        Creates a fuzzy fingerprint from the signal.
        Same service + similar signal type = same fingerprint.
        """
        signal_type = self._classify_signal(raw_signal)
        key = f"{service}:{signal_type}"
        return hashlib.sha256(key.encode()).hexdigest()

    def _classify_signal(self, raw_signal: dict) -> str:
        """Classify a signal into a broad category for fingerprinting."""
        if not raw_signal:
            return "unknown"

        signal_str = json.dumps(raw_signal).lower()

        if any(k in signal_str for k in ["cpu", "processor"]):
            return "high_cpu"
        if any(k in signal_str for k in ["memory", "oom", "heap"]):
            return "memory_pressure"
        if any(k in signal_str for k in ["latency", "timeout", "slow"]):
            return "latency_spike"
        if any(k in signal_str for k in ["error_rate", "5xx", "exception"]):
            return "error_rate_spike"
        if any(k in signal_str for k in ["connection", "pool", "db"]):
            return "connection_exhaustion"
        if any(k in signal_str for k in ["disk", "storage", "iops"]):
            return "disk_pressure"
        return "general_degradation"

    # ── DB Helpers ───────────────────────────────────────────────────────────

    async def _find_similar_patterns(self, fingerprint: str, service: str) -> list[IncidentPattern]:
        """Find patterns with the same fingerprint OR same service."""
        result = await self.db.execute(
            select(IncidentPattern)
            .where(
                (IncidentPattern.fingerprint == fingerprint) |
                (IncidentPattern.service_hint == service)
            )
            .order_by(IncidentPattern.occurrence_count.desc())
            .limit(3)
        )
        return result.scalars().all()

    async def _find_exact_pattern(self, fingerprint: str) -> IncidentPattern | None:
        result = await self.db.execute(
            select(IncidentPattern).where(IncidentPattern.fingerprint == fingerprint)
        )
        return result.scalar_one_or_none()

    async def _get_incident(self, incident_id: str) -> Incident | None:
        result = await self.db.execute(select(Incident).where(Incident.id == incident_id))
        return result.scalar_one_or_none()

    async def _get_finding(self, incident_id: str, agent: AgentName) -> Finding | None:
        result = await self.db.execute(
            select(Finding)
            .where(Finding.incident_id == incident_id, Finding.agent == agent)
            .order_by(Finding.created_at.desc())
        )
        return result.scalar_one_or_none()

    async def _get_remediation_summary(self, incident_id: str) -> str | None:
        finding = await self._get_finding(incident_id, AgentName.REMEDIATION)
        if finding and finding.details:
            return finding.details.get("remediation_summary")
        return None

    @staticmethod
    def _rolling_avg(old_avg: float | None, old_count: int, new_value: float | None) -> float | None:
        if new_value is None:
            return old_avg
        if old_avg is None:
            return new_value
        return (old_avg * old_count + new_value) / (old_count + 1)

    async def handle(self, *args, **kwargs):
        pass  # Memory Agent is called directly via recall() and store()
