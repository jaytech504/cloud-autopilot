from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.monitor_agent import MonitorAgent
from backend.agents.root_cause_agent import RootCauseAgent
from backend.agents.remediation_agent import RemediationAgent
from backend.agents.memory_agent import MemoryAgent
from backend.db.models import IncidentStatus


class AgentOrchestrator:
    """
    Coordinates the full incident lifecycle:

      Monitor → Memory Recall → Root Cause → Remediation → Memory Store

    Also handles HiTL approval routing from the API layer.
    """

    def __init__(self, db: AsyncSession):
        self.db = db
        self.monitor = MonitorAgent(db)
        self.root_cause = RootCauseAgent(db)
        self.remediation = RemediationAgent(db)
        self.memory = MemoryAgent(db)

    # ── Scheduled: called every MONITOR_POLL_INTERVAL ────────────────────────

    async def run_monitor_cycle(self):
        """
        One monitoring cycle. Detects anomalies and kicks off
        investigation pipelines for any new incidents.
        """
        new_incidents = await self.monitor.handle()
        for incident in new_incidents:
            # Fire-and-forget the investigation pipeline per incident
            import asyncio
            asyncio.create_task(
                self.investigate_incident(
                    incident_id=incident["id"],
                    service=incident["service"],
                    raw_signal=incident.get("raw_signal", {}),
                )
            )

    # ── Incident Investigation Pipeline ──────────────────────────────────────

    async def investigate_incident(self, incident_id: str, service: str, raw_signal: dict):
        """
        Full pipeline for a single incident:
        1. Memory recall (gives RCA agent context from past incidents)
        2. Root cause analysis
        3. Remediation execution
        4. Memory store (learn from this incident)
        """
        logger.info(f"[Orchestrator] Starting investigation pipeline for {incident_id}")

        from backend.db.session import AsyncSessionLocal
        from backend.api.actions import register_orchestrator, _orchestrators

        async with AsyncSessionLocal() as db:
            local_orch = AgentOrchestrator(db)
            register_orchestrator(incident_id, local_orch)
            try:
                # Step 1: Memory recall
                memory_context = await local_orch.memory.recall(service, raw_signal)

                # Step 2: Root cause analysis
                root_cause = await local_orch.root_cause.handle(
                    incident_id=incident_id,
                    service=service,
                    raw_signal=raw_signal,
                    memory_context=memory_context if memory_context["similar_patterns"] else None,
                )

                # Step 3: Remediation (if RCA produced recommendations)
                if root_cause.get("recommended_actions"):
                    await local_orch.remediation.handle(
                        incident_id=incident_id,
                        service=service,
                        root_cause_finding=root_cause,
                    )

                # Step 4: Store pattern in memory after resolution
                await local_orch._mark_resolved_and_store(incident_id)
                await db.commit()

            except Exception as e:
                logger.error(f"[Orchestrator] Pipeline failed for {incident_id}: {e}")
                await db.rollback()
                raise
            finally:
                _orchestrators.pop(incident_id, None)

    async def _mark_resolved_and_store(self, incident_id: str):
        from sqlalchemy import select
        from datetime import datetime
        from backend.db.models import Incident

        result = await self.db.execute(select(Incident).where(Incident.id == incident_id))
        incident = result.scalar_one_or_none()

        if incident and incident.status not in (IncidentStatus.RESOLVED, IncidentStatus.CLOSED):
            incident.status = IncidentStatus.RESOLVED
            incident.resolved_at = datetime.utcnow()
            await self.db.flush()

        await self.memory.store(incident_id)

    # ── HiTL Routing ─────────────────────────────────────────────────────────

    def resolve_approval(self, action_id: str, approved: bool, approved_by: str = "operator"):
        """
        Called by the API when a human approves or rejects an action.
        Routes the decision back to the RemediationAgent's waiting coroutine.
        """
        logger.info(f"[Orchestrator] HiTL decision for {action_id}: {'approved' if approved else 'rejected'} by {approved_by}")
        self.remediation.resolve_approval(action_id, approved)
