from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database import UserModel


async def get_user_by_id(db: AsyncSession, user_id: int) -> UserModel | None:
    return await db.get(UserModel, user_id, options=[selectinload(UserModel.group)])
