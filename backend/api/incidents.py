from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc
from backend.db.session import get_db
from backend.db.models import Incident, Finding, Action, AgentStep

router = APIRouter()


@router.get("")
async def list_incidents(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Incident).order_by(desc(Incident.created_at)).limit(50)
    )
    incidents = result.scalars().all()
    return [
        {
            "id": i.id,
            "title": i.title,
            "service": i.service,
            "severity": i.severity.value,
            "status": i.status.value,
            "created_at": i.created_at.isoformat(),
            "resolved_at": i.resolved_at.isoformat() if i.resolved_at else None,
        }
        for i in incidents
    ]


@router.get("/{incident_id}")
async def get_incident(incident_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Incident).where(Incident.id == incident_id))
    incident = result.scalar_one_or_none()
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")

    findings_result = await db.execute(
        select(Finding).where(Finding.incident_id == incident_id)
    )
    actions_result = await db.execute(
        select(Action).where(Action.incident_id == incident_id)
    )
    steps_result = await db.execute(
        select(AgentStep)
        .where(AgentStep.incident_id == incident_id)
        .order_by(AgentStep.created_at)
    )

    findings = findings_result.scalars().all()
    actions = actions_result.scalars().all()
    steps = steps_result.scalars().all()

    return {
        "id": incident.id,
        "title": incident.title,
        "description": incident.description,
        "service": incident.service,
        "severity": incident.severity.value,
        "status": incident.status.value,
        "raw_signal": incident.raw_signal,
        "similar_incident_ids": incident.similar_incident_ids,
        "created_at": incident.created_at.isoformat(),
        "resolved_at": incident.resolved_at.isoformat() if incident.resolved_at else None,
        "findings": [
            {
                "id": f.id,
                "agent": f.agent.value,
                "summary": f.summary,
                "details": f.details,
                "confidence": f.confidence,
                "created_at": f.created_at.isoformat(),
            }
            for f in findings
        ],
        "actions": [
            {
                "id": a.id,
                "action_type": a.action_type,
                "parameters": a.parameters,
                "reasoning": a.reasoning,
                "requires_approval": a.requires_approval,
                "status": a.status.value,
                "approved_by": a.approved_by,
                "outcome": a.outcome,
                "created_at": a.created_at.isoformat(),
            }
            for a in actions
        ],
        "agent_steps": [
            {
                "id": s.id,
                "agent": s.agent.value,
                "step_type": s.step_type,
                "content": s.content,
                "tool_name": s.tool_name,
                "tool_output": s.tool_output,
                "created_at": s.created_at.isoformat(),
            }
            for s in steps
        ],
    }
