import json
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.agents.chat import run_chat_agent
from src.api.dependencies import get_current_user
from src.database.models import Case, ChatMessage
from src.database.session import get_db
from src.schemas.api_schemas import ChatMessageIn, ChatMessageOut, CurrentUser
from src.serializers.chat import fetch_messages_for_case

router = APIRouter()


@router.get("/{case_id}/chat", response_model=list[ChatMessageOut])
async def get_chat_messages(
    case_id: str,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ChatMessage]:
    messages = await fetch_messages_for_case(db, user_id=current_user.user_id, case_id=case_id)
    if messages is None:
        raise HTTPException(status_code=404, detail="Case not found")
    return messages


@router.post("/{case_id}/chat")
async def post_chat_message(
    case_id: str,
    body: ChatMessageIn,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    result = await db.execute(
        select(Case)
        .where(Case.id == case_id, Case.user_id == current_user.user_id)
        .options(selectinload(Case.steps))
    )
    case = result.scalar_one_or_none()
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    if case.status != "COMPLETED":
        raise HTTPException(status_code=422, detail="Chat is only available for completed cases")

    history = await fetch_messages_for_case(db, user_id=current_user.user_id, case_id=case_id)
    if history is None:
        history = []

    user_msg = ChatMessage(
        id=str(uuid.uuid4()),
        case_id=case_id,
        role="user",
        content=body.content,
    )
    db.add(user_msg)
    await db.commit()

    async def _stream():
        assistant_content: list[str] = []

        async for chunk in run_chat_agent(body.content, case.steps, history):
            yield chunk
            try:
                raw = chunk.removeprefix("data: ").strip()
                payload = json.loads(raw)
                if payload.get("type") == "chat_token":
                    assistant_content.append(payload["content"])
            except (ValueError, KeyError):
                pass

        assistant_msg = ChatMessage(
            id=str(uuid.uuid4()),
            case_id=case_id,
            role="assistant",
            content="".join(assistant_content),
        )
        db.add(assistant_msg)
        await db.commit()

        yield f"data: {json.dumps({'type': 'chat_saved', 'message_id': assistant_msg.id})}\n\n"

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
