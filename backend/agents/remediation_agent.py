import uuid
import asyncio
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from backend.agents.base import BaseAgent, Tool
from backend.db.models import AgentName, Action, ActionStatus, IncidentStatus, Finding
from backend.tools.alibaba_cloud import AliyunCloudTools
from backend.core.websocket_manager import ws_manager

# Actions that require human approval before execution
DESTRUCTIVE_ACTIONS = {"rollback_deploy", "delete_resource", "scale_down", "restart_database"}
# Actions that are safe to auto-execute
SAFE_ACTIONS = {"restart_service", "scale_up", "flush_cache", "clear_temp_files"}


class RemediationAgent(BaseAgent):
    """
    Takes a root cause finding and executes a remediation plan.
    Safe actions execute automatically. Destructive actions pause
    and wait for human approval via the HiTL WebSocket flow.
    """

    name = AgentName.REMEDIATION
    system_prompt = """You are the Remediation Agent for a cloud autopilot system.
You receive a root cause analysis and must plan and execute the appropriate remediation.

Available actions (safe, auto-execute): restart_service, scale_up, flush_cache, clear_temp_files
Available actions (destructive, require human approval): rollback_deploy, delete_resource, scale_down, restart_database

Guidelines:
1. Start with the least invasive action first
2. After each action, verify it had the intended effect before proceeding
3. For destructive actions, always explain your reasoning clearly so a human can make an informed decision
4. If an action is rejected by a human, replan with an alternative approach

Return a JSON conclusion:
{
  "remediation_summary": "What was done and the outcome",
  "actions_taken": ["action1", "action2"],
  "incident_resolved": true/false,
  "follow_up_required": "Description of any follow-up needed, or null"
}"""

    def __init__(self, db_session: AsyncSession):
        super().__init__(db_session)
        self.cloud_tools = AliyunCloudTools()
        # HiTL: action_id -> asyncio.Event (set when human responds)
        self._pending_approvals: dict[str, asyncio.Event] = {}
        self._approval_decisions: dict[str, bool] = {}
        self._register_tools()

    def _register_tools(self):
        # Safe actions
        self.register_tool(Tool(
            name="restart_service",
            description="Restart a service container/process on the ECS instance",
            parameters={
                "type": "object",
                "properties": {
                    "service_name": {"type": "string"},
                    "instance_id": {"type": "string"},
                },
                "required": ["service_name"],
            },
            func=self._wrapped_safe_action("restart_service", self.cloud_tools.restart_service),
        ))

        self.register_tool(Tool(
            name="scale_up",
            description="Increase the number of running replicas for a service",
            parameters={
                "type": "object",
                "properties": {
                    "service_name": {"type": "string"},
                    "replicas": {"type": "integer", "description": "Target replica count"},
                },
                "required": ["service_name", "replicas"],
            },
            func=self._wrapped_safe_action("scale_up", self.cloud_tools.scale_up),
        ))

        self.register_tool(Tool(
            name="flush_cache",
            description="Flush the Redis cache for a service",
            parameters={
                "type": "object",
                "properties": {"service_name": {"type": "string"}},
                "required": ["service_name"],
            },
            func=self._wrapped_safe_action("flush_cache", self.cloud_tools.flush_cache),
        ))

        # Destructive actions (go through HiTL)
        self.register_tool(Tool(
            name="rollback_deploy",
            description="Roll back a service to a previous deployment version (REQUIRES HUMAN APPROVAL)",
            parameters={
                "type": "object",
                "properties": {
                    "service_name": {"type": "string"},
                    "target_version": {"type": "string", "description": "Version tag to roll back to"},
                    "reasoning": {"type": "string", "description": "Why this rollback is necessary"},
                },
                "required": ["service_name", "target_version", "reasoning"],
            },
            func=self._wrapped_destructive_action("rollback_deploy", self.cloud_tools.rollback_deploy),
        ))

        self.register_tool(Tool(
            name="restart_database",
            description="Restart the database instance (REQUIRES HUMAN APPROVAL — causes downtime)",
            parameters={
                "type": "object",
                "properties": {
                    "service_name": {"type": "string"},
                    "reasoning": {"type": "string"},
                },
                "required": ["service_name", "reasoning"],
            },
            func=self._wrapped_destructive_action("restart_database", self.cloud_tools.restart_database),
        ))

        self.register_tool(Tool(
            name="verify_service_health",
            description="Check if a service is healthy after remediation",
            parameters={
                "type": "object",
                "properties": {"service_name": {"type": "string"}},
                "required": ["service_name"],
            },
            func=self.cloud_tools.get_latency_stats,
        ))

    # ── HiTL Wrappers ────────────────────────────────────────────────────────

    def _wrapped_safe_action(self, action_type: str, func):
        async def wrapper(**kwargs):
            action_id = await self._create_action_record(
                action_type=action_type,
                parameters=kwargs,
                reasoning=kwargs.pop("reasoning", "Auto-remediation"),
                requires_approval=False,
            )
            result = await func(**kwargs)
            await self._update_action_outcome(action_id, ActionStatus.SUCCEEDED, str(result))
            return result
        return wrapper

    def _wrapped_destructive_action(self, action_type: str, func):
        async def wrapper(**kwargs):
            reasoning = kwargs.pop("reasoning", "Remediation required")
            action_id = await self._create_action_record(
                action_type=action_type,
                parameters=kwargs,
                reasoning=reasoning,
                requires_approval=True,
            )

            # Broadcast HiTL request — frontend will show Approve/Reject
            incident_id = self._current_incident_id
            await ws_manager.emit_hitl_request(
                incident_id=incident_id,
                action_id=action_id,
                action_type=action_type,
                parameters=kwargs,
                reasoning=reasoning,
            )

            # Wait for human decision (timeout after 10 minutes)
            approved = await self._wait_for_approval(action_id, timeout=600)

            if approved:
                await self._update_action_outcome(action_id, ActionStatus.EXECUTING, "Approved by human")
                result = await func(**kwargs)
                await self._update_action_outcome(action_id, ActionStatus.SUCCEEDED, str(result))
                return result
            else:
                await self._update_action_outcome(action_id, ActionStatus.REJECTED, "Rejected by human")
                return {"status": "rejected", "message": "Human operator rejected this action. Replanning..."}
        return wrapper

    async def _wait_for_approval(self, action_id: str, timeout: int = 600) -> bool:
        event = asyncio.Event()
        self._pending_approvals[action_id] = event
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            return self._approval_decisions.get(action_id, False)
        except asyncio.TimeoutError:
            logger.warning(f"[Remediation] HiTL timeout for action {action_id}")
            return False
        finally:
            self._pending_approvals.pop(action_id, None)
            self._approval_decisions.pop(action_id, None)

    def resolve_approval(self, action_id: str, approved: bool):
        """Called by the API endpoint when a human approves/rejects."""
        self._approval_decisions[action_id] = approved
        event = self._pending_approvals.get(action_id)
        if event:
            event.set()

    # ── Main Entry Point ─────────────────────────────────────────────────────

    async def handle(self, incident_id: str, service: str, root_cause_finding: dict) -> dict:
        self._current_incident_id = incident_id
        await self._update_incident_status(incident_id, IncidentStatus.REMEDIATING)

        task = f"""Remediate this incident for service '{service}'.

Root cause analysis:
{root_cause_finding}

Execute the recommended actions. Start with safe actions first.
For each action, verify it worked before moving to the next.
If the first action resolves the incident, stop there — don't execute unnecessary actions."""

        result = await self.run(task=task, incident_id=incident_id)

        if result.get("incident_resolved"):
            await self._update_incident_status(incident_id, IncidentStatus.RESOLVED)

        return result

    # ── DB Helpers ───────────────────────────────────────────────────────────

    async def _create_action_record(self, action_type: str, parameters: dict,
                                     reasoning: str, requires_approval: bool) -> str:
        action_id = str(uuid.uuid4())
        action = Action(
            id=action_id,
            incident_id=self._current_incident_id,
            action_type=action_type,
            parameters=parameters,
            reasoning=reasoning,
            requires_approval=requires_approval,
            status=ActionStatus.AWAITING_APPROVAL if requires_approval else ActionStatus.EXECUTING,
        )
        self.db.add(action)
        await self.db.flush()
        return action_id

    async def _update_action_outcome(self, action_id: str, status: ActionStatus, outcome: str):
        result = await self.db.execute(select(Action).where(Action.id == action_id))
        action = result.scalar_one_or_none()
        if action:
            action.status = status
            action.outcome = outcome
            if status in (ActionStatus.SUCCEEDED, ActionStatus.FAILED):
                from datetime import datetime
                action.executed_at = datetime.utcnow()
            await self.db.flush()

    async def _update_incident_status(self, incident_id: str, status: IncidentStatus):
        from backend.db.models import Incident
        result = await self.db.execute(select(Incident).where(Incident.id == incident_id))
        incident = result.scalar_one_or_none()
        if incident:
            incident.status = status
            await self.db.flush()
        await ws_manager.emit_incident_update(incident_id, status.value)
