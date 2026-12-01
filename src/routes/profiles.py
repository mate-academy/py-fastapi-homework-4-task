from datetime import date
from io import BytesIO
from typing import cast

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    status,
)
from fastapi.encoders import jsonable_encoder
from PIL import Image
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from config import get_jwt_auth_manager, get_s3_storage_client
from database import UserGroupEnum, UserModel, UserProfileModel, get_db
from exceptions import BaseSecurityError
from schemas.profiles import ProfileCreateSchema, ProfileResponseSchema
from security.http import get_token
from security.interfaces import JWTAuthManagerInterface
from storages import S3StorageInterface

router = APIRouter(prefix="/users", tags=["profiles"])


def _has_elevated_permissions(user: UserModel) -> bool:
    if user.group is None:
        return False
    return user.group.name in (UserGroupEnum.ADMIN, UserGroupEnum.MODERATOR)


def _detect_avatar_extension(avatar_bytes: bytes) -> str:
    try:
        with Image.open(BytesIO(avatar_bytes)) as img:
            fmt = (img.format or "").upper()
    except OSError:
        fmt = ""

    if fmt == "PNG":
        return "png"
    return "jpg"


def get_profile_form(
    first_name: str = Form(...),
    last_name: str = Form(...),
    gender: str = Form(...),
    date_of_birth: date = Form(...),
    info: str = Form(...),
    avatar: UploadFile = File(...),
) -> ProfileCreateSchema:
    try:
        return ProfileCreateSchema(
            first_name=first_name,
            last_name=last_name,
            gender=gender,
            date_of_birth=date_of_birth,
            info=info,
            avatar=avatar,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=jsonable_encoder(
                exc.errors(include_input=False),
                custom_encoder={BaseException: str},
            ),
        ) from exc


@router.post(
    "/{user_id}/profile/",
    response_model=ProfileResponseSchema,
    status_code=status.HTTP_201_CREATED,
    summary="Create User Profile",
    description="Create a profile for a user with avatar upload to S3 storage.",
)
async def create_user_profile(
    user_id: int,
    profile_data: ProfileCreateSchema = Depends(get_profile_form),
    token: str = Depends(get_token),
    db: AsyncSession = Depends(get_db),
    jwt_manager: JWTAuthManagerInterface = Depends(get_jwt_auth_manager),
    s3_client: S3StorageInterface = Depends(get_s3_storage_client),
) -> ProfileResponseSchema:
    try:
        payload = jwt_manager.decode_access_token(token)
    except BaseSecurityError as exc:
        raw_message = str(exc)
        if "expired" in raw_message.lower():
            detail = "Token has expired."
        else:
            detail = "Invalid token."
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=detail,
        ) from exc

    token_user_id = payload.get("user_id")
    if token_user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload.",
        )

    actor_stmt = (
        select(UserModel)
        .options(joinedload(UserModel.group))
        .where(UserModel.id == int(token_user_id))
    )
    actor_user = (await db.execute(actor_stmt)).scalars().first()
    if not actor_user or not actor_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or not active.",
        )

    if int(token_user_id) != user_id and not _has_elevated_permissions(actor_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to edit this profile.",
        )

    stmt = (
        select(UserModel)
        .options(joinedload(UserModel.group), joinedload(UserModel.profile))
        .where(UserModel.id == user_id)
    )
    target_user = (await db.execute(stmt)).scalars().first()

    if not target_user or not target_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or not active.",
        )

    if target_user.profile is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User already has a profile.",
        )

    avatar_bytes = await profile_data.avatar.read()
    extension = _detect_avatar_extension(avatar_bytes)
    file_name = f"avatars/{user_id}_avatar.{extension}"

    try:
        await s3_client.upload_file(file_name=file_name, file_data=avatar_bytes)
        avatar_url = await s3_client.get_file_url(file_name=file_name)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to upload avatar. Please try again later.",
        ) from exc

    profile = UserProfileModel(
        user_id=user_id,
        first_name=profile_data.first_name,
        last_name=profile_data.last_name,
        gender=cast(UserProfileModel.gender.type.enum_class, profile_data.gender),
        date_of_birth=profile_data.date_of_birth,
        info=profile_data.info,
        avatar=file_name,
    )

    try:
        db.add(profile)
        await db.commit()
        await db.refresh(profile)
    except SQLAlchemyError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to upload avatar. Please try again later.",
        ) from exc

    response_data = ProfileResponseSchema.model_validate(profile)
    response_data.avatar = avatar_url
    return response_data
