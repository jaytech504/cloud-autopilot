import json
import uuid
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional
from openai import AsyncOpenAI
from loguru import logger

from backend.core.config import get_settings
from backend.core.websocket_manager import ws_manager
from backend.db.models import AgentName, AgentStep

settings = get_settings()


class Tool:
    """Wraps a Python function as a tool the agent can call."""

    def __init__(self, name: str, description: str, parameters: dict, func: Callable):
        self.name = name
        self.description = description
        self.parameters = parameters
        self.func = func

    def to_openai_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class BaseAgent(ABC):
    """
    Base class for all Cloud Autopilot agents.

    Implements a ReAct (Reason + Act) loop using Qwen via the OpenAI-compatible
    endpoint. Every thought and tool call is:
      1. Streamed to the frontend via WebSocket
      2. Persisted to the agent_steps table
    """

    name: AgentName = None
    system_prompt: str = ""

    def __init__(self, db_session=None):
        self.db = db_session
        self.client = AsyncOpenAI(
            api_key=settings.qwen_api_key,
            base_url=settings.qwen_base_url,
        )
        self._tools: Dict[str, Tool] = {}

    def register_tool(self, tool: Tool):
        self._tools[tool.name] = tool

    # ── Core ReAct Loop ──────────────────────────────────────────────────────

    async def run(self, task: str, incident_id: str = None, context: dict = None) -> dict:
        """
        Entry point. Runs the full ReAct loop for a given task.
        Returns a structured result dict when the agent concludes.
        """
        logger.info(f"[{self.name}] Starting task: {task[:80]}...")
        messages = self._build_initial_messages(task, context)
        max_iterations = 10
        iteration = 0

        while iteration < max_iterations:
            iteration += 1
            response = await self._call_qwen(messages)
            message = response.choices[0].message

            # ── Agent is thinking / concluding (text response) ──────────────
            if message.content:
                await self._log_step(
                    incident_id=incident_id,
                    step_type="thought",
                    content=message.content,
                )

            # ── Agent wants to call a tool ───────────────────────────────────
            if message.tool_calls:
                messages.append({"role": "assistant", "content": message.content, "tool_calls": [
                    {"id": tc.id, "type": "function", "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    }} for tc in message.tool_calls
                ]})

                for tool_call in message.tool_calls:
                    result = await self._execute_tool(
                        tool_call.function.name,
                        json.loads(tool_call.function.arguments),
                        incident_id=incident_id,
                    )
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": json.dumps(result),
                    })
                continue

            # ── No tool calls = agent has concluded ──────────────────────────
            conclusion = self._extract_conclusion(message.content)
            await self._log_step(
                incident_id=incident_id,
                step_type="conclusion",
                content=message.content,
            )
            logger.info(f"[{self.name}] Task complete after {iteration} iterations.")
            return conclusion

        logger.warning(f"[{self.name}] Hit max iterations ({max_iterations}).")
        return {"status": "max_iterations_reached", "partial_content": messages[-1].get("content", "")}

    # ── Qwen API Call ────────────────────────────────────────────────────────

    async def _call_qwen(self, messages: List[dict]):
        tools = [t.to_openai_schema() for t in self._tools.values()]
        kwargs = {
            "model": settings.qwen_model,
            "messages": messages,
            "max_tokens": 2048,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        return await self.client.chat.completions.create(**kwargs)

    # ── Tool Execution ───────────────────────────────────────────────────────

    async def _execute_tool(self, tool_name: str, arguments: dict, incident_id: str = None) -> Any:
        await self._log_step(
            incident_id=incident_id,
            step_type="tool_call",
            content=f"Calling tool: {tool_name}",
            tool_name=tool_name,
            tool_input=arguments,
        )

        tool = self._tools.get(tool_name)
        if not tool:
            result = {"error": f"Unknown tool: {tool_name}"}
        else:
            try:
                result = await tool.func(**arguments)
            except Exception as e:
                result = {"error": str(e)}
                logger.error(f"[{self.name}] Tool {tool_name} failed: {e}")

        await self._log_step(
            incident_id=incident_id,
            step_type="observation",
            content=f"Tool result: {str(result)[:300]}",
            tool_name=tool_name,
            tool_output=result,
        )
        return result

    # ── Logging ──────────────────────────────────────────────────────────────

    async def _log_step(self, incident_id: str, step_type: str, content: str,
                         tool_name: str = None, tool_input: dict = None, tool_output=None):
        # 1. Send to frontend via WebSocket
        await ws_manager.emit_agent_step(
            incident_id=incident_id or "system",
            agent=self.name.value if self.name else "unknown",
            step_type=step_type,
            content=content,
            tool_name=tool_name,
            tool_output=tool_output,
        )

        # 2. Persist to DB
        if self.db:
            step = AgentStep(
                id=str(uuid.uuid4()),
                incident_id=incident_id,
                agent=self.name,
                step_type=step_type,
                content=content,
                tool_name=tool_name,
                tool_input=tool_input,
                tool_output=tool_output if isinstance(tool_output, (dict, list)) else None,
            )
            self.db.add(step)
            await self.db.flush()

    # ── Helpers ──────────────────────────────────────────────────────────────

    def _build_initial_messages(self, task: str, context: dict = None) -> List[dict]:
        system = self.system_prompt
        if context:
            system += f"\n\nContext:\n{json.dumps(context, indent=2)}"
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": task},
        ]

    def _extract_conclusion(self, content: str) -> dict:
        """
        Try to parse a JSON conclusion from the agent's final message.
        Falls back to a plain text result if no JSON found.
        """
        if not content:
            return {"summary": "No conclusion provided."}
        try:
            start = content.find("{")
            end = content.rfind("}") + 1
            if start != -1 and end > start:
                return json.loads(content[start:end])
        except Exception:
            pass
        return {"summary": content}

    @abstractmethod
    async def handle(self, *args, **kwargs) -> dict:
        """Each agent implements its own high-level entry point."""
        pass
