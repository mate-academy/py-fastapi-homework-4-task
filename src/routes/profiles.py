from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, status
from fastapi.params import Depends

from config import get_s3_storage_client
from crud.profiles import is_user_profile_exist, create_profile
from crud.users import get_user_by_id
from database import SessionDep, UserGroupEnum
from exceptions import BaseS3Error
from permissions.users import ActiveUserDep
from schemas.profiles import ProfileResponseSchema, ProfileCreateWithAvatar
from storages import S3StorageInterface

router = APIRouter()


@router.post(
    "/users/{user_id}/profile/",
    response_model=ProfileResponseSchema,
    responses={
        400: {"description": "User already has a profile or avatar problem."},
        401: {
            "description": "Token is missing, invalid or authentication data problem"
        },
        403: {"description": "Can't create profile for other user if not admin"},
        500: {"description": "Failed to upload avatar. Please try again later."},
    },
    status_code=201,
)
async def create_user_profile(
    db: SessionDep,
    user: ActiveUserDep,
    profile_data: Annotated[
        ProfileCreateWithAvatar, Depends(ProfileCreateWithAvatar.as_schema)
    ],
    s3_client: Annotated[S3StorageInterface, Depends(get_s3_storage_client)],
    user_id: int,
):
    user_to_create = await get_user_by_id(db=db, user_id=user_id)

    if user.id != user_id and user.group.name != UserGroupEnum.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to edit this profile.",
        )

    if not user_to_create or not user_to_create.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or not active.",
        )

    if await is_user_profile_exist(db=db, user_id=user_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User already has a profile.",
        )

    try:
        file_name = profile_data.avatar.filename
        if file_name is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Avatar filename is required.",
            )

        file_extension = Path(file_name).suffix.lower() or ".jpg"
        file_name = f"avatars/{user_id}_avatar{file_extension}"

        await s3_client.upload_file(
            file_name=file_name,
            file_data=await profile_data.avatar.read(),
        )
    except BaseS3Error:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to upload avatar. Please try again later.",
        )

    profile = await create_profile(
        db=db,
        profile_data=profile_data,
        user_id=user_id,
        file_key=file_name,
    )

    return ProfileResponseSchema(
        id=profile.id,
        user_id=profile.user_id,
        first_name=profile.first_name,
        last_name=profile.last_name,
        gender=profile.gender,
        date_of_birth=profile.date_of_birth,
        info=profile.info,
        avatar=await s3_client.get_file_url(file_name=file_name),
    )
