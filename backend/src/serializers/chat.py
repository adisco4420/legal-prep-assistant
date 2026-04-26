from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.models import Case, ChatMessage


async def fetch_messages_for_case(
    db: AsyncSession,
    *,
    user_id: str,
    case_id: str,
) -> list[ChatMessage] | None:
    """Return chat messages for a case, or None if the case doesn't belong to this user."""
    owns = await db.execute(
        select(Case.id).where(Case.id == case_id, Case.user_id == user_id)
    )
    if owns.scalar_one_or_none() is None:
        return None
    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.case_id == case_id)
        .order_by(ChatMessage.created_at)
    )
    return list(result.scalars().all())
