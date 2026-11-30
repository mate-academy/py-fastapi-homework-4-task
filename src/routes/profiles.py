from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from config import get_jwt_auth_manager, get_s3_storage_client
from database import UserGroupEnum, UserModel, UserProfileModel, get_db
from exceptions import BaseS3Error, BaseSecurityError
from schemas.profiles import ProfileCreateSchema, ProfileResponseSchema
from security.http import get_token
from security.interfaces import JWTAuthManagerInterface
from storages import S3StorageInterface

router = APIRouter()


def get_authenticated_user_id(
    token: Annotated[str, Depends(get_token)],
    jwt_manager: Annotated[JWTAuthManagerInterface, Depends(get_jwt_auth_manager)],
) -> int:
    try:
        user_id = jwt_manager.decode_access_token(token).get("user_id")
    except BaseSecurityError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    if type(user_id) is not int or user_id < 1:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token.")
    return user_id


@router.post(
    "/users/{user_id}/profile/",
    response_model=ProfileResponseSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_user_profile(
    user_id: int,
    authenticated_user_id: Annotated[int, Depends(get_authenticated_user_id)],
    data: Annotated[ProfileCreateSchema, Depends(ProfileCreateSchema.from_form)],
    db: Annotated[AsyncSession, Depends(get_db)],
    s3_client: Annotated[S3StorageInterface, Depends(get_s3_storage_client)],
) -> ProfileResponseSchema:
    inactive_user_detail = "User not found or not active."
    if authenticated_user_id != user_id:
        actor = await db.scalar(
            select(UserModel).options(joinedload(UserModel.group)).where(UserModel.id == authenticated_user_id)
        )
        if not actor or not actor.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=inactive_user_detail)
        if not actor.group or not actor.has_group(UserGroupEnum.ADMIN):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to edit this profile.",
            )

    user = await db.get(UserModel, user_id)
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=inactive_user_detail)

    existing_profile = select(UserProfileModel.id).where(UserProfileModel.user_id == user_id)
    duplicate_detail = "User already has a profile."
    if await db.scalar(existing_profile) is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=duplicate_detail)

    avatar_bytes = await data.avatar.read()
    extension = "png" if avatar_bytes.startswith(b"\x89PNG\r\n\x1a\n") else "jpg"
    avatar_key = f"avatars/{user_id}_avatar.{extension}"
    fields = data.model_dump(exclude={"avatar"})
    profile = UserProfileModel(**fields, user_id=user_id, avatar=avatar_key)
    db.add(profile)

    try:
        # Claim the unique profile slot before writing the avatar to storage.
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if await db.scalar(existing_profile) is not None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=duplicate_detail) from exc
        raise

    try:
        response = ProfileResponseSchema(
            **fields,
            id=profile.id,
            user_id=user_id,
            avatar=await s3_client.get_file_url(avatar_key),
        )
        await s3_client.upload_file(avatar_key, avatar_bytes)
    except BaseS3Error as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to upload avatar. Please try again later.",
        ) from exc

    await db.commit()
    return response
