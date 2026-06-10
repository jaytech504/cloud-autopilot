from datetime import datetime
from enum import Enum as PyEnum
from sqlalchemy import (
    Column, String, Text, Float, Integer, Boolean,
    DateTime, ForeignKey, Enum, JSON, func
)
from sqlalchemy.orm import DeclarativeBase, relationship
from sqlalchemy.ext.asyncio import AsyncAttrs


class Base(AsyncAttrs, DeclarativeBase):
    pass


# ─── Enums ────────────────────────────────────────────────────────────────────

class IncidentSeverity(str, PyEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class IncidentStatus(str, PyEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    REMEDIATING = "remediating"
    AWAITING_APPROVAL = "awaiting_approval"
    RESOLVED = "resolved"
    CLOSED = "closed"


class ActionStatus(str, PyEnum):
    PENDING = "pending"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTING = "executing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class AgentName(str, PyEnum):
    MONITOR = "monitor"
    INCIDENT = "incident"
    ROOT_CAUSE = "root_cause"
    REMEDIATION = "remediation"
    SECURITY = "security"
    COST = "cost"
    MEMORY = "memory"


# ─── Models ───────────────────────────────────────────────────────────────────

class Incident(Base):
    """
    An incident is declared when the Monitor Agent detects an anomaly.
    It is the central entity everything else hangs off.
    """
    __tablename__ = "incidents"

    id = Column(String, primary_key=True)                        # UUID
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    service = Column(String(100), nullable=False)                # which service triggered this
    severity = Column(Enum(IncidentSeverity), default=IncidentSeverity.MEDIUM)
    status = Column(Enum(IncidentStatus), default=IncidentStatus.OPEN)
    raw_signal = Column(JSON, nullable=True)                     # raw metrics/logs that triggered
    similar_incident_ids = Column(JSON, default=list)            # memory agent populated
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)

    findings = relationship("Finding", back_populates="incident", cascade="all, delete-orphan")
    actions = relationship("Action", back_populates="incident", cascade="all, delete-orphan")
    agent_steps = relationship("AgentStep", back_populates="incident", cascade="all, delete-orphan")


class Finding(Base):
    """
    What a specific agent discovered about an incident.
    Each agent writes its own Finding — root cause agent writes root cause,
    security agent writes security findings, etc.
    """
    __tablename__ = "findings"

    id = Column(String, primary_key=True)
    incident_id = Column(String, ForeignKey("incidents.id"), nullable=False)
    agent = Column(Enum(AgentName), nullable=False)
    summary = Column(Text, nullable=False)
    details = Column(JSON, nullable=True)                        # structured agent output
    confidence = Column(Float, default=0.0)                      # 0.0 – 1.0
    created_at = Column(DateTime, default=datetime.utcnow)

    incident = relationship("Incident", back_populates="findings")


class Action(Base):
    """
    A remediation action proposed or taken by the Remediation Agent.
    Destructive actions go through human approval (HiTL).
    """
    __tablename__ = "actions"

    id = Column(String, primary_key=True)
    incident_id = Column(String, ForeignKey("incidents.id"), nullable=False)
    action_type = Column(String(100), nullable=False)            # restart_service, rollback, etc.
    parameters = Column(JSON, nullable=True)                     # action params
    reasoning = Column(Text, nullable=True)                      # why the agent chose this
    requires_approval = Column(Boolean, default=False)
    status = Column(Enum(ActionStatus), default=ActionStatus.PENDING)
    approved_by = Column(String(100), nullable=True)             # human username
    outcome = Column(Text, nullable=True)
    executed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    incident = relationship("Incident", back_populates="actions")


class AgentStep(Base):
    """
    Every single step in an agent's ReAct loop — Thought, Action, Observation.
    This is what powers the live reasoning trace in the dashboard.
    """
    __tablename__ = "agent_steps"

    id = Column(String, primary_key=True)
    incident_id = Column(String, ForeignKey("incidents.id"), nullable=True)   # None for scheduled agents
    agent = Column(Enum(AgentName), nullable=False)
    step_type = Column(String(20), nullable=False)               # thought | tool_call | observation | conclusion
    content = Column(Text, nullable=False)
    tool_name = Column(String(100), nullable=True)               # if tool_call
    tool_input = Column(JSON, nullable=True)
    tool_output = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    incident = relationship("Incident", back_populates="agent_steps")


class IncidentPattern(Base):
    """
    The Memory Agent extracts patterns from resolved incidents.
    Used for fast recall: 'this looks like pattern X, which resolved via Y'.
    """
    __tablename__ = "incident_patterns"

    id = Column(String, primary_key=True)
    fingerprint = Column(String(64), unique=True, nullable=False)  # hash of signal characteristics
    description = Column(Text, nullable=False)
    service_hint = Column(String(100), nullable=True)
    typical_root_cause = Column(Text, nullable=True)
    successful_remediation = Column(Text, nullable=True)
    occurrence_count = Column(Integer, default=1)
    avg_resolution_minutes = Column(Float, nullable=True)
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)
    example_incident_ids = Column(JSON, default=list)             # up to 5 example incident IDs


class MonitoredService(Base):
    """
    Services that the Monitor Agent watches.
    """
    __tablename__ = "monitored_services"

    id = Column(String, primary_key=True)
    name = Column(String(100), unique=True, nullable=False)
    instance_id = Column(String(100), nullable=True)             # Alibaba Cloud ECS instance ID
    endpoint = Column(String(255), nullable=True)                # health check URL
    cpu_threshold = Column(Float, default=85.0)                  # % to trigger alert
    memory_threshold = Column(Float, default=90.0)
    latency_threshold_ms = Column(Float, default=2000.0)
    error_rate_threshold = Column(Float, default=5.0)            # % errors per minute
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
