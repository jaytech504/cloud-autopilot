from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from backend.db.session import get_db
from backend.db.models import Action, ActionStatus

router = APIRouter()

# Global reference to the orchestrator (set on startup from main.py)
# We use a simple module-level dict to avoid circular imports
_orchestrators: dict = {}


def register_orchestrator(incident_id: str, orchestrator):
    _orchestrators[incident_id] = orchestrator


class ApprovalRequest(BaseModel):
    approved: bool
    approved_by: str = "operator"


@router.post("/{action_id}/approve")
async def approve_action(
    action_id: str,
    body: ApprovalRequest,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Action).where(Action.id == action_id))
    action = result.scalar_one_or_none()
    if not action:
        raise HTTPException(status_code=404, detail="Action not found")

    if action.status != ActionStatus.AWAITING_APPROVAL:
        raise HTTPException(
            status_code=400,
            detail=f"Action is not awaiting approval (current status: {action.status.value})"
        )

    # Update record immediately for UI responsiveness
    action.approved_by = body.approved_by
    action.status = ActionStatus.APPROVED if body.approved else ActionStatus.REJECTED
    await db.commit()

    # Route the decision to the waiting RemediationAgent coroutine
    # The orchestrator for this incident should have registered itself
    orchestrator = _orchestrators.get(action.incident_id)
    if orchestrator:
        orchestrator.resolve_approval(action_id, body.approved)
    else:
        # Fallback: signal via a simple in-memory store that the agent polls
        from backend.core.approval_store import approval_store
        approval_store.set(action_id, body.approved)

    return {
        "action_id": action_id,
        "approved": body.approved,
        "approved_by": body.approved_by,
        "message": "Approval processed" if body.approved else "Action rejected",
    }


@router.get("/{action_id}")
async def get_action(action_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Action).where(Action.id == action_id))
    action = result.scalar_one_or_none()
    if not action:
        raise HTTPException(status_code=404, detail="Action not found")
    return {
        "id": action.id,
        "incident_id": action.incident_id,
        "action_type": action.action_type,
        "parameters": action.parameters,
        "reasoning": action.reasoning,
        "requires_approval": action.requires_approval,
        "status": action.status.value,
        "approved_by": action.approved_by,
        "outcome": action.outcome,
        "created_at": action.created_at.isoformat(),
    }
