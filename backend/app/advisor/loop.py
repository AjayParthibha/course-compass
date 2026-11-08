"""One advisor turn: stream the model's reply, run tool calls through MCP, repeat.

Yields the SSE events the chat panel renders. Every model call and tool call is
logged to agent_events for cost and evaluation numbers. Which model answers is the
provider's business (providers.py).
"""

import json
import time
from collections.abc import AsyncIterator

from mcp.client import Client
from sqlalchemy.orm import Session

from app import models
from app.advisor import providers
from app.advisor.mcp_server import build_server
from app.advisor.prompts import SYSTEM, context_block
from app.advisor.tools import ToolContext, tool_schemas
from app.config import get_settings
from app.schemas.advisor import DoneEvent, ErrorEvent, TextEvent, ToolEndEvent, ToolStartEvent

MAX_RESULT_CHARS = 20_000


def get_conversation(db: Session, student: models.Student, conversation_id: int | None):
    if conversation_id:
        convo = db.get(models.Conversation, conversation_id)
        if convo and convo.student_id == student.id:
            return convo
    convo = models.Conversation(student_id=student.id)
    db.add(convo)
    db.commit()
    return convo


def _tool_output(result) -> tuple[str, str]:
    """(text for the model, summary for the UI) from an MCP CallToolResult."""
    text = "".join(getattr(c, "text", "") for c in result.content)
    if result.is_error:
        return text, f"error: {text[:80]}"
    try:
        payload = json.loads(text)
        return json.dumps(payload.get("data"), default=str)[:MAX_RESULT_CHARS], payload["summary"]
    except (ValueError, KeyError):
        return text[:MAX_RESULT_CHARS], text[:80]


async def run_turn(
    db: Session, student: models.Student, conversation_id: int | None, user_text: str
) -> AsyncIterator:
    settings = get_settings()
    convo = get_conversation(db, student, conversation_id)
    history = [item for m in convo.messages for item in m.content]
    new_rows = [
        models.Message(
            conversation_id=convo.id, role="user", content=[{"role": "user", "content": user_text}]
        )
    ]
    ui_events: list = []

    def emit(event):
        ui_events.append(event)
        return event

    if problem := providers.configured(settings):
        yield emit(ErrorEvent(message=problem))
        yield DoneEvent(conversation_id=convo.id)
        return

    ctx = ToolContext(db=db, student=student, conversation_id=convo.id)
    model = providers.chat(settings, SYSTEM, context_block(db, student, convo.id), tool_schemas())
    model.start(history, user_text)

    try:
        async with Client(build_server(ctx)) as mcp:
            for _ in range(settings.max_tool_calls + 1):
                started = time.monotonic()
                async for delta in model.stream():
                    yield emit(TextEvent(delta=delta))
                step = model.last
                db.add(
                    models.AgentEvent(
                        conversation_id=convo.id,
                        kind="llm",
                        name=step.model,
                        model=step.model,
                        input_tokens=step.input_tokens,
                        output_tokens=step.output_tokens,
                        cache_read_tokens=step.cached_tokens,
                        latency_ms=int((time.monotonic() - started) * 1000),
                    )
                )
                if step.stored:
                    new_rows.append(
                        models.Message(
                            conversation_id=convo.id, role="assistant", content=step.stored
                        )
                    )
                if step.refused:
                    yield emit(ErrorEvent(message="The advisor couldn't help with that request."))
                    break
                if step.error:
                    yield emit(ErrorEvent(message=step.error))
                    break
                if not step.calls:
                    break

                results = []
                for call in step.calls:
                    yield emit(ToolStartEvent(id=call.id, name=call.name, args=call.args))
                    started = time.monotonic()
                    result = await mcp.call_tool(call.name, call.args)
                    text, summary = _tool_output(result)
                    db.add(
                        models.AgentEvent(
                            conversation_id=convo.id,
                            kind="tool",
                            name=call.name,
                            input=call.args,
                            summary=summary,
                            latency_ms=int((time.monotonic() - started) * 1000),
                        )
                    )
                    yield emit(
                        ToolEndEvent(
                            id=call.id, name=call.name, summary=summary, ok=not result.is_error
                        )
                    )
                    for e in ctx.events:
                        yield emit(e)
                    ctx.events.clear()
                    results.append((call, text, result.is_error))

                new_rows.append(
                    models.Message(
                        conversation_id=convo.id, role="tool", content=model.add_results(results)
                    )
                )
                if ctx.end_turn:
                    break
    except Exception as e:  # the provider's API error; anything else is re-raised
        if not _api_error(e):
            raise
        yield emit(ErrorEvent(message=f"The advisor hit an API error: {_message(e)}"))

    new_rows[0].events = [TextEvent(delta=user_text).model_dump()]
    if len(new_rows) > 1:
        new_rows[-1].events = [e.model_dump(mode="json") for e in ui_events]
    db.add_all(new_rows)
    db.commit()
    yield DoneEvent(conversation_id=convo.id)


def _api_error(e: Exception) -> bool:
    module = type(e).__module__.split(".")[0]
    return module in ("openai", "anthropic") and type(e).__name__.endswith("Error")


def _message(e: Exception) -> str:
    return getattr(e, "message", None) or str(e)
