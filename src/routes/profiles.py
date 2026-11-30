from datetime import date
from io import BytesIO
from typing import Optional, cast

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from PIL import Image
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


@router.post(
    "/{user_id}/profile/",
    response_model=ProfileResponseSchema,
    status_code=status.HTTP_201_CREATED,
    summary="Create User Profile",
    description="Create a profile for a user with avatar upload to S3 storage.",
)
async def create_user_profile(
    user_id: int,
    request: Request,
    first_name: Optional[str] = Form(default=None),
    last_name: Optional[str] = Form(default=None),
    gender: Optional[str] = Form(default=None),
    date_of_birth: Optional[date] = Form(default=None),
    info: Optional[str] = Form(default=None),
    avatar: Optional[UploadFile] = File(default=None),
    db: AsyncSession = Depends(get_db),
    jwt_manager: JWTAuthManagerInterface = Depends(get_jwt_auth_manager),
    s3_client: S3StorageInterface = Depends(get_s3_storage_client),
) -> ProfileResponseSchema:
    token = get_token(request)

    try:
        payload = jwt_manager.decode_access_token(token)
    except BaseSecurityError as exc:
        detail = str(exc) or "Token has expired."
        if "expired" not in detail.lower():
            detail = "Token has expired."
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

    if int(token_user_id) != user_id:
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
        if not _has_elevated_permissions(actor_user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to edit this profile.",
            )

    if target_user.profile is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User already has a profile.",
        )

    if (
        first_name is None
        or last_name is None
        or gender is None
        or date_of_birth is None
        or info is None
        or avatar is None
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Missing required profile fields.",
        )

    try:
        validated_data = ProfileCreateSchema(
            first_name=first_name,
            last_name=last_name,
            gender=gender,
            date_of_birth=date_of_birth,
            info=info,
            avatar=avatar,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    avatar_bytes = await validated_data.avatar.read()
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
        first_name=validated_data.first_name,
        last_name=validated_data.last_name,
        gender=cast(UserProfileModel.gender.type.enum_class, validated_data.gender),
        date_of_birth=validated_data.date_of_birth,
        info=validated_data.info,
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
