import uuid
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.base import BaseAgent, Tool
from backend.db.models import AgentName, Finding, IncidentStatus
from backend.tools.alibaba_cloud import AliyunCloudTools
from backend.core.websocket_manager import ws_manager


class RootCauseAgent(BaseAgent):
    """
    Investigates an active incident. Uses the ReAct loop to gather evidence
    from logs, metrics, deployment history, and infrastructure changes,
    then produces a root cause finding.
    """

    name = AgentName.ROOT_CAUSE
    system_prompt = """You are the Root Cause Analysis Agent for a cloud autopilot system.
You investigate incidents methodically like a senior SRE.

Investigation approach:
1. Start with the time the incident began
2. Check what changed around that time (deployments, config changes, infra changes)
3. Look at logs for error patterns
4. Check resource utilization (CPU, memory, DB connections, disk)
5. Look for correlation between different signals
6. Form a hypothesis, then test it with more data

Common root causes to consider:
- Recent bad deployment (code regression, memory leak, missing env var)
- Resource exhaustion (OOM, disk full, connection pool exhausted)
- Dependency failure (downstream service, database, external API)
- Traffic spike exceeding capacity
- Infrastructure issue (hardware, network)
- Misconfiguration

Return a JSON conclusion:
{
  "root_cause": "Clear one-sentence description",
  "evidence": ["evidence point 1", "evidence point 2"],
  "confidence": 0.0-1.0,
  "contributing_factors": ["factor 1", "factor 2"],
  "recommended_actions": [
    {"action": "restart_service", "priority": "high", "reasoning": "..."},
    {"action": "rollback_deploy", "priority": "medium", "reasoning": "..."}
  ],
  "requires_human_review": true/false
}"""

    def __init__(self, db_session: AsyncSession):
        super().__init__(db_session)
        self.cloud_tools = AliyunCloudTools()
        self._register_tools()

    def _register_tools(self):
        self.register_tool(Tool(
            name="get_recent_logs",
            description="Fetch recent logs for a service filtered by severity",
            parameters={
                "type": "object",
                "properties": {
                    "service_name": {"type": "string"},
                    "minutes": {"type": "integer", "default": 15},
                    "level": {"type": "string", "enum": ["error", "warn", "info", "all"], "default": "error"},
                },
                "required": ["service_name"],
            },
            func=self.cloud_tools.get_recent_logs,
        ))

        self.register_tool(Tool(
            name="get_deploy_history",
            description="Get recent deployment history for a service — what was deployed and when",
            parameters={
                "type": "object",
                "properties": {
                    "service_name": {"type": "string"},
                    "hours_back": {"type": "integer", "default": 24},
                },
                "required": ["service_name"],
            },
            func=self.cloud_tools.get_deploy_history,
        ))

        self.register_tool(Tool(
            name="get_service_metrics",
            description="Get detailed metrics (CPU, memory, connections, disk) for a service",
            parameters={
                "type": "object",
                "properties": {
                    "instance_id": {"type": "string"},
                    "service_name": {"type": "string"},
                },
                "required": ["service_name"],
            },
            func=self.cloud_tools.get_service_metrics,
        ))

        self.register_tool(Tool(
            name="get_db_metrics",
            description="Get database connection count, slow queries, and lock waits",
            parameters={
                "type": "object",
                "properties": {
                    "service_name": {"type": "string"},
                },
                "required": ["service_name"],
            },
            func=self.cloud_tools.get_db_metrics,
        ))

        self.register_tool(Tool(
            name="get_infra_changes",
            description="Get recent infrastructure changes (security group, config, scaling events)",
            parameters={
                "type": "object",
                "properties": {
                    "service_name": {"type": "string"},
                    "hours_back": {"type": "integer", "default": 6},
                },
                "required": ["service_name"],
            },
            func=self.cloud_tools.get_infra_changes,
        ))

    # ── Main Entry Point ─────────────────────────────────────────────────────

    async def handle(self, incident_id: str, service: str, raw_signal: dict,
                     memory_context: dict = None) -> dict:
        """
        Investigate an incident and write a Finding to the database.
        Returns the finding dict.
        """
        await self._update_incident_status(incident_id, IncidentStatus.INVESTIGATING)

        context = {"raw_signal": raw_signal}
        if memory_context:
            context["similar_past_incidents"] = memory_context

        task = f"""Investigate this incident for service '{service}'.

Raw signal that triggered the incident:
{raw_signal}

{f"Memory context (similar past incidents): {memory_context}" if memory_context else ""}

Use the available tools to investigate deeply. Start with logs and deploy history around the incident start time, 
then check metrics and database. Form a root cause hypothesis and test it."""

        result = await self.run(task=task, incident_id=incident_id, context=context)

        # Persist finding
        finding = Finding(
            id=str(uuid.uuid4()),
            incident_id=incident_id,
            agent=AgentName.ROOT_CAUSE,
            summary=result.get("root_cause", "Root cause undetermined"),
            details=result,
            confidence=result.get("confidence", 0.5),
        )
        self.db.add(finding)
        await self.db.flush()

        logger.info(f"[RootCause] Finding for {incident_id}: {finding.summary}")
        return result

    async def _update_incident_status(self, incident_id: str, status: IncidentStatus):
        from sqlalchemy import select
        from backend.db.models import Incident
        result = await self.db.execute(select(Incident).where(Incident.id == incident_id))
        incident = result.scalar_one_or_none()
        if incident:
            incident.status = status
            await self.db.flush()
        await ws_manager.emit_incident_update(incident_id, status.value)
