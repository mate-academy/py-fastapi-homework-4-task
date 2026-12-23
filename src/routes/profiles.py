from fastapi import APIRouter, Depends, HTTPException, status, Form
from schemas.profiles import ProfileResponseSchema, ProfileValidationRequestSchema
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database import (
    get_db,
    UserModel,
    UserProfileModel,
    UserGroupEnum
)
from security.interfaces import JWTAuthManagerInterface
from storages.interfaces import S3StorageInterface
from config import get_jwt_auth_manager, get_s3_storage_client
from security.http import get_token
from exceptions import S3FileUploadError


router = APIRouter()


@router.post(
    "/users/{user_id}/profile/",
    status_code=status.HTTP_201_CREATED,
    response_model=ProfileResponseSchema
)
async def create_user_profile(
    user_id: int,
    user: ProfileValidationRequestSchema = Form(...),
    token: str = Depends(get_token),
    jwt_manager: JWTAuthManagerInterface = Depends(get_jwt_auth_manager),
    s3_client: S3StorageInterface = Depends(get_s3_storage_client),
    db: AsyncSession = Depends(get_db)
):
    jwt_manager.verify_access_token_or_raise(token)
    result = await db.execute(
        select(UserModel)
        .where(UserModel.id == user_id)
    )
    existing_user = result.scalar_one_or_none()

    if existing_user is None or not existing_user.is_active:
        raise HTTPException(status_code=401, detail="User not found or not active.")

    payload = jwt_manager.decode_access_token(token)
    current_user_id = payload["user_id"]
    result = await db.execute(
        select(UserModel)
        .options(selectinload(UserModel.group))
        .where(UserModel.id == current_user_id)
    )
    current_user = result.scalar_one_or_none()

    if current_user_id != user_id and current_user.group.name != UserGroupEnum.ADMIN:
        raise HTTPException(status_code=403, detail="You don't have permission to edit this profile.")

    result = await db.execute(
        select(UserModel)
        .options(selectinload(UserModel.profile))
        .where(UserModel.id == user_id)
    )

    if existing_user.profile is not None:
        raise HTTPException(status_code=400, detail="User already has a profile.")

    file_name = f"avatars/{user_id}_{user.avatar.filename}"
    file_data = await user.avatar.read()

    try:
        await s3_client.upload_file(
            file_name=file_name,
            file_data=file_data
        )
    except S3FileUploadError:
        raise HTTPException(status_code=500, detail="Failed to upload avatar. Please try again later.")

    avatar_url = await s3_client.get_file_url(file_name)
    user_profile_data = UserProfileModel(
        first_name=user.first_name,
        last_name=user.last_name,
        avatar=avatar_url,
        gender=user.gender,
        date_of_birth=user.date_of_birth,
        info=user.info,
        user_id=existing_user.id
    )

    db.add(user_profile_data)
    await db.commit()
    await db.refresh(user_profile_data)

    return user_profile_data
