from sqlalchemy import select, exists
from sqlalchemy.ext.asyncio import AsyncSession

from database import UserProfileModel
from schemas.profiles import ProfileCreateWithAvatar


async def create_profile(
    db: AsyncSession, profile_data: ProfileCreateWithAvatar, file_key: str, user_id: int
) -> UserProfileModel:
    profile = UserProfileModel(
        **profile_data.model_dump(exclude={"avatar"}), avatar=file_key, user_id=user_id
    )
    db.add(profile)

    await db.commit()
    await db.refresh(profile)
    return profile


async def is_user_profile_exist(db: AsyncSession, user_id: int) -> bool:
    return bool(
        await db.scalar(select(exists().where(UserProfileModel.user_id == user_id)))
    )
