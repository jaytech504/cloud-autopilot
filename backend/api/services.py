from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import Optional
import uuid

from backend.db.session import get_db
from backend.db.models import MonitoredService

router = APIRouter()


class ServiceCreate(BaseModel):
    name: str
    instance_id: Optional[str] = None
    endpoint: Optional[str] = None
    cpu_threshold: float = 85.0
    memory_threshold: float = 90.0
    latency_threshold_ms: float = 2000.0
    error_rate_threshold: float = 5.0


@router.get("")
async def list_services(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(MonitoredService).where(MonitoredService.is_active == True))
    services = result.scalars().all()
    return [
        {
            "id": s.id,
            "name": s.name,
            "instance_id": s.instance_id,
            "endpoint": s.endpoint,
            "cpu_threshold": s.cpu_threshold,
            "memory_threshold": s.memory_threshold,
            "latency_threshold_ms": s.latency_threshold_ms,
            "error_rate_threshold": s.error_rate_threshold,
            "is_active": s.is_active,
        }
        for s in services
    ]


@router.post("")
async def create_service(body: ServiceCreate, db: AsyncSession = Depends(get_db)):
    service = MonitoredService(
        id=str(uuid.uuid4()),
        **body.model_dump(),
    )
    db.add(service)
    await db.commit()
    return {"id": service.id, "name": service.name, "message": "Service registered for monitoring"}


@router.delete("/{service_id}")
async def deactivate_service(service_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(MonitoredService).where(MonitoredService.id == service_id))
    service = result.scalar_one_or_none()
    if not service:
        raise HTTPException(status_code=404, detail="Service not found")
    service.is_active = False
    await db.commit()
    return {"message": f"Service {service.name} deactivated"}
