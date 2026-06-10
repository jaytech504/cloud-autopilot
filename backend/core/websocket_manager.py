import json
from typing import Dict, Set
from fastapi import WebSocket
from loguru import logger


class WebSocketManager:
    """
    Manages active WebSocket connections.
    Broadcasts agent steps, incident updates, and HiTL approval requests
    to all connected frontend clients in real time.
    """

    def __init__(self):
        # incident_id -> set of connected websockets
        self._incident_connections: Dict[str, Set[WebSocket]] = {}
        # global connections (receive all events)
        self._global_connections: Set[WebSocket] = set()

    async def connect_global(self, ws: WebSocket):
        await ws.accept()
        self._global_connections.add(ws)
        logger.info(f"Global WS connected. Total: {len(self._global_connections)}")

    async def connect_incident(self, ws: WebSocket, incident_id: str):
        await ws.accept()
        self._incident_connections.setdefault(incident_id, set()).add(ws)
        logger.info(f"Incident WS connected: {incident_id}")

    def disconnect(self, ws: WebSocket, incident_id: str = None):
        self._global_connections.discard(ws)
        if incident_id and incident_id in self._incident_connections:
            self._incident_connections[incident_id].discard(ws)

    async def broadcast(self, event_type: str, payload: dict, incident_id: str = None):
        """
        Send an event to:
        - All global connections
        - All connections subscribed to this specific incident (if incident_id given)
        """
        message = json.dumps({"type": event_type, "payload": payload})
        dead = set()

        targets = set(self._global_connections)
        if incident_id and incident_id in self._incident_connections:
            targets |= self._incident_connections[incident_id]

        for ws in targets:
            try:
                await ws.send_text(message)
            except Exception:
                dead.add(ws)

        # Clean up dead connections
        for ws in dead:
            self._global_connections.discard(ws)
            if incident_id:
                self._incident_connections.get(incident_id, set()).discard(ws)

    # ── Convenience broadcast helpers ────────────────────────────────────────

    async def emit_agent_step(self, incident_id: str, agent: str, step_type: str, content: str,
                               tool_name: str = None, tool_output=None):
        await self.broadcast("agent_step", {
            "incident_id": incident_id,
            "agent": agent,
            "step_type": step_type,   # thought | tool_call | observation | conclusion
            "content": content,
            "tool_name": tool_name,
            "tool_output": tool_output,
        }, incident_id=incident_id)

    async def emit_incident_update(self, incident_id: str, status: str, severity: str = None):
        await self.broadcast("incident_update", {
            "incident_id": incident_id,
            "status": status,
            "severity": severity,
        })

    async def emit_hitl_request(self, incident_id: str, action_id: str, action_type: str,
                                 parameters: dict, reasoning: str):
        """Pause the agent loop and ask a human to approve/reject a destructive action."""
        await self.broadcast("hitl_request", {
            "incident_id": incident_id,
            "action_id": action_id,
            "action_type": action_type,
            "parameters": parameters,
            "reasoning": reasoning,
        })

    async def emit_new_incident(self, incident: dict):
        await self.broadcast("new_incident", incident)

    async def emit_memory_recall(self, incident_id: str, patterns: list):
        await self.broadcast("memory_recall", {
            "incident_id": incident_id,
            "patterns": patterns,
        }, incident_id=incident_id)


# Singleton — imported by agents and API routes
ws_manager = WebSocketManager()
