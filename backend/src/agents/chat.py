"""Chat agent.

Streams a token-by-token assistant reply for a conversational follow-up question
about a completed litigation brief. Context is built from the pipeline step results
stored in the database (extraction, strategy, drafting, QA).
"""

import json
import time
from collections.abc import AsyncGenerator
from typing import cast

from openai import AsyncStream
from openai.types.chat import ChatCompletionChunk, ChatCompletionMessageParam

from src.agents.prompts import CHAT_PROMPT
from src.core.logging import get_logger
from src.core.openai_client import get_async_client
from src.database.models import AgentStep, ChatMessage

logger = get_logger(__name__)


def _build_context_block(steps: list[AgentStep]) -> str:
    """Serialize pipeline step results into a readable context string."""
    step_by_name = {s.step_name: s.result for s in steps if s.result}

    parts: list[str] = ["--- CASE CONTEXT ---"]

    extraction = step_by_name.get("extraction")
    if extraction:
        facts = extraction.get("core_facts", [])
        timeline = extraction.get("chronological_timeline", [])
        entities = extraction.get("entities", [])
        parts.append("## Facts\n" + "\n".join(f"- {f}" for f in facts))
        if entities:
            entity_lines = [f"- {e.get('name')} ({e.get('type')}, {e.get('role')})" for e in entities]
            parts.append("## Parties\n" + "\n".join(entity_lines))
        if timeline:
            tl_lines = [f"- {t.get('date')}: {t.get('event')}" for t in timeline]
            parts.append("## Timeline\n" + "\n".join(tl_lines))

    strategy = step_by_name.get("strategy")
    if strategy:
        issues = strategy.get("legal_issues", [])
        laws = strategy.get("applicable_laws", [])
        reasoning = strategy.get("legal_reasoning", "")
        arguments = strategy.get("arguments", [])
        parts.append("## Legal Issues\n" + "\n".join(f"- {i}" for i in issues))
        if laws:
            parts.append("## Applicable Laws\n" + "\n".join(f"- {law}" for law in laws))
        if arguments:
            arg_lines = []
            for a in arguments:
                arg_lines.append(
                    f"- Issue: {a.get('issue')}\n"
                    f"  Law: {a.get('applicable_kenyan_law')}\n"
                    f"  Argument: {a.get('argument_summary')}"
                )
            parts.append("## Arguments\n" + "\n".join(arg_lines))
        if reasoning:
            parts.append(f"## Legal Reasoning\n{reasoning}")

    drafting = step_by_name.get("drafting")
    if drafting:
        brief_md = drafting.get("brief_markdown", "")
        if brief_md:
            parts.append(f"## Drafted Brief\n{brief_md}")

    qa = step_by_name.get("qa")
    if qa:
        risk = qa.get("risk_level", "")
        warnings = qa.get("hallucination_warnings", [])
        missing = qa.get("missing_logic", [])
        parts.append(f"## QA Risk Level: {risk}")
        if warnings:
            parts.append("### Hallucination Warnings\n" + "\n".join(f"- {w}" for w in warnings))
        if missing:
            parts.append("### Missing Logic\n" + "\n".join(f"- {m}" for m in missing))

    parts.append("--- END CONTEXT ---")
    return "\n\n".join(parts)


async def run_chat_agent(
    user_message: str,
    steps: list[AgentStep],
    history: list[ChatMessage],
) -> AsyncGenerator[str, None]:
    """Stream the assistant reply as SSE-formatted strings.

    Yields ``{"type": "chat_token", "content": "..."}`` events for each token,
    followed by a single ``{"type": "chat_complete"}`` event when done.
    The caller is responsible for persisting the assembled response.
    """
    from src.core.config import settings

    client = get_async_client()
    context_block = _build_context_block(steps)

    messages: list[ChatCompletionMessageParam] = [
        {"role": "system", "content": f"{CHAT_PROMPT}\n\n{context_block}"},
    ]
    for msg in history:
        messages.append({"role": msg.role, "content": msg.content})  # type: ignore[arg-type,misc]
    messages.append({"role": "user", "content": user_message})

    logger.info("llm_call_start", agent="chat", model=settings.model)
    start = time.monotonic()

    stream = cast(
        AsyncStream[ChatCompletionChunk],
        await client.chat.completions.create(
            model=settings.model,
            messages=messages,
            temperature=0.3,
            max_tokens=settings.chat_max_tokens,
            stream=True,
        ),
    )

    prompt_tokens = 0
    completion_tokens = 0

    async for chunk in stream:
        delta = chunk.choices[0].delta.content if chunk.choices else None
        if delta:
            completion_tokens += 1
            yield f"data: {json.dumps({'type': 'chat_token', 'content': delta})}\n\n"

        if chunk.usage:
            prompt_tokens = chunk.usage.prompt_tokens or 0
            completion_tokens = chunk.usage.completion_tokens or completion_tokens

    duration_ms = round((time.monotonic() - start) * 1000, 1)
    logger.info(
        "llm_call_complete",
        agent="chat",
        model=settings.model,
        duration_ms=duration_ms,
        prompt_tokens=prompt_tokens or None,
        completion_tokens=completion_tokens or None,
    )

    yield f"data: {json.dumps({'type': 'chat_complete'})}\n\n"
