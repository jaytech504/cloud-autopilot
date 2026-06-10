import uuid
from datetime import datetime
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from backend.agents.base import BaseAgent, Tool
from backend.db.models import AgentName, Incident, IncidentSeverity, IncidentStatus, MonitoredService
from backend.core.websocket_manager import ws_manager
from backend.tools.alibaba_cloud import AliyunCloudTools


class MonitorAgent(BaseAgent):
    """
    Runs on a schedule. Polls CloudMonitor and SLS logs for every
    registered service and fires an incident when thresholds are breached.
    """

    name = AgentName.MONITOR
    system_prompt = """You are the Monitor Agent for a cloud infrastructure autopilot system.
Your job is to analyze metrics and logs from cloud services and determine if an incident should be declared.

When analyzing data:
1. Check all provided metrics against their configured thresholds
2. Look for patterns that indicate degradation (sustained high CPU, latency spikes, error rate increases)
3. Assign a severity: LOW (minor degradation), MEDIUM (service impacted), HIGH (service degraded), CRITICAL (service down)
4. Return a JSON conclusion with this structure:
{
  "should_declare_incident": true/false,
  "severity": "low|medium|high|critical",
  "title": "Short incident title",
  "description": "What you observed and why this is concerning",
  "service": "service name",
  "signals": { "metric": "value" }
}

Be conservative — only declare incidents for genuine anomalies, not normal fluctuations."""

    def __init__(self, db_session: AsyncSession):
        super().__init__(db_session)
        self.cloud_tools = AliyunCloudTools()
        self._register_tools()

    def _register_tools(self):
        self.register_tool(Tool(
            name="get_service_metrics",
            description="Get current CPU, memory, disk, and network metrics for a service instance",
            parameters={
                "type": "object",
                "properties": {
                    "instance_id": {"type": "string", "description": "Alibaba Cloud ECS instance ID"},
                    "service_name": {"type": "string"},
                },
                "required": ["instance_id", "service_name"],
            },
            func=self.cloud_tools.get_service_metrics,
        ))

        self.register_tool(Tool(
            name="get_recent_logs",
            description="Get recent error and warning log entries for a service from SLS",
            parameters={
                "type": "object",
                "properties": {
                    "service_name": {"type": "string"},
                    "minutes": {"type": "integer", "description": "How many minutes back to look", "default": 5},
                },
                "required": ["service_name"],
            },
            func=self.cloud_tools.get_recent_logs,
        ))

        self.register_tool(Tool(
            name="get_latency_stats",
            description="Get p50/p95/p99 latency and error rate for a service endpoint",
            parameters={
                "type": "object",
                "properties": {
                    "endpoint": {"type": "string", "description": "Service health/metrics endpoint URL"},
                    "service_name": {"type": "string"},
                },
                "required": ["endpoint", "service_name"],
            },
            func=self.cloud_tools.get_latency_stats,
        ))

    # ── Main Entry Point ─────────────────────────────────────────────────────

    async def handle(self) -> list[dict]:
        """
        Called by the scheduler every MONITOR_POLL_INTERVAL seconds.
        Checks all active services and returns a list of newly created incidents.
        """
        services = await self._get_active_services()
        new_incidents = []

        for service in services:
            try:
                incident = await self._check_service(service)
                if incident:
                    new_incidents.append(incident)
            except Exception as e:
                logger.error(f"[Monitor] Error checking {service.name}: {e}")

        return new_incidents

    async def _check_service(self, service: MonitoredService) -> dict | None:
        """Run the ReAct loop for one service and declare an incident if needed."""
        task = f"""Check the health of service '{service.name}'.
Instance ID: {service.instance_id or 'N/A'}
Endpoint: {service.endpoint or 'N/A'}
Thresholds: CPU>{service.cpu_threshold}%, Memory>{service.memory_threshold}%, Latency>{service.latency_threshold_ms}ms, ErrorRate>{service.error_rate_threshold}%

Use the available tools to gather current metrics and logs, then decide if an incident should be declared."""

        result = await self.run(task=task, incident_id=None)

        if result.get("should_declare_incident"):
            return await self._declare_incident(result, service)
        return None

    async def _declare_incident(self, analysis: dict, service: MonitoredService) -> dict:
        severity_map = {
            "low": IncidentSeverity.LOW,
            "medium": IncidentSeverity.MEDIUM,
            "high": IncidentSeverity.HIGH,
            "critical": IncidentSeverity.CRITICAL,
        }
        incident_id = str(uuid.uuid4())
        incident = Incident(
            id=incident_id,
            title=analysis.get("title", f"Anomaly detected in {service.name}"),
            description=analysis.get("description", ""),
            service=service.name,
            severity=severity_map.get(analysis.get("severity", "medium"), IncidentSeverity.MEDIUM),
            status=IncidentStatus.OPEN,
            raw_signal=analysis.get("signals", {}),
        )
        self.db.add(incident)
        await self.db.flush()

        incident_dict = {
            "id": incident_id,
            "title": incident.title,
            "service": incident.service,
            "severity": incident.severity.value,
            "status": incident.status.value,
            "created_at": incident.created_at.isoformat(),
        }

        await ws_manager.emit_new_incident(incident_dict)
        logger.info(f"[Monitor] Incident declared: {incident.title} [{incident.severity.value}]")
        return incident_dict

    async def _get_active_services(self) -> list[MonitoredService]:
        result = await self.db.execute(
            select(MonitoredService).where(MonitoredService.is_active == True)
        )
        return result.scalars().all()
