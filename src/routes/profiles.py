from datetime import date
import logging
from pathlib import Path
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from config.dependencies import (
    get_jwt_auth_manager,
    get_s3_storage_client,
)
from database import get_db
from database.models.accounts import (
    GenderEnum,
    UserGroupEnum,
    UserModel,
    UserProfileModel,
)
from exceptions.storage import BaseS3Error
from schemas.profiles import ProfileResponseSchema
from security.interfaces import JWTAuthManagerInterface
from storages.interfaces import S3StorageInterface
from validation import (
    validate_birth_date,
    validate_gender,
    validate_image,
    validate_name,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["profiles"])

_CONTENT_TYPE_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
}


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header is missing",
        )
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format. Expected 'Bearer <token>'",
        )
    return token


def _require_form_value(value: str | None, field_name: str) -> str:
    if value is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{field_name} field is required.",
        )
    return value


def _resolve_avatar_extension(avatar: UploadFile) -> str:
    if avatar.content_type:
        ext = _CONTENT_TYPE_TO_EXT.get(avatar.content_type.lower())
        if ext:
            return ext
    if avatar.filename:
        suffix = Path(avatar.filename).suffix.lower()
        if suffix in {".jpg", ".jpeg"}:
            return ".jpg"
        if suffix == ".png":
            return ".png"
    return ".jpg"


async def _cleanup_s3_object(
    s3_client: S3StorageInterface,
    object_key: str,
) -> None:
    delete_fn = getattr(s3_client, "delete_file", None)
    if not callable(delete_fn):
        return
    try:
        result = delete_fn(object_key)
        if hasattr(result, "__await__"):
            await result
    except Exception as exc:
        logger.warning(
            "Failed to rollback S3 object %s after DB error: %s",
            object_key,
            exc,
        )


@router.post(
    "/users/{user_id}/profile/",
    response_model=ProfileResponseSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_profile(
    user_id: int,
    first_name: Annotated[str | None, Form()] = None,
    last_name: Annotated[str | None, Form()] = None,
    gender: Annotated[str | None, Form()] = None,
    date_of_birth: Annotated[date | None, Form()] = None,
    info: Annotated[str | None, Form()] = None,
    avatar: Annotated[UploadFile | None, File()] = None,
    authorization: Annotated[str | None, Header()] = None,
    db: AsyncSession = Depends(get_db),
    jwt_manager: JWTAuthManagerInterface = Depends(get_jwt_auth_manager),
    s3_client: S3StorageInterface = Depends(get_s3_storage_client),
) -> ProfileResponseSchema:
    token = _extract_bearer_token(authorization)
    try:
        payload = jwt_manager.decode_access_token(token)
        current_user_id = int(payload["user_id"])
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired.",
        ) from exc

    current_user = await db.scalar(
        select(UserModel)
        .options(joinedload(UserModel.group))
        .where(UserModel.id == current_user_id)
    )
    if not current_user or not current_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or not active.",
        )

    target_user = await db.scalar(select(UserModel).where(UserModel.id == user_id))
    if not target_user or not target_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or not active.",
        )

    group_name = getattr(getattr(current_user, "group", None), "name", None)
    is_admin = group_name == UserGroupEnum.ADMIN
    if current_user.id != target_user.id and not is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to edit this profile.",
        )

    existing_profile = await db.scalar(
        select(UserProfileModel).where(UserProfileModel.user_id == target_user.id)
    )
    if existing_profile:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User already has a profile.",
        )

    cleaned_info = info.strip() if info is not None else ""
    if not cleaned_info:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Info field cannot be empty or contain only spaces.",
        )

    required_first_name = _require_form_value(first_name, "First name")
    required_last_name = _require_form_value(last_name, "Last name")
    required_gender = _require_form_value(gender, "Gender")
    if date_of_birth is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Date of birth field is required.",
        )

    try:
        validate_name(required_first_name)
        validate_name(required_last_name)
        validate_gender(required_gender)
        validate_birth_date(date_of_birth)
        validate_image(avatar)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    object_key: str | None = None
    avatar_url: str | None = None

    if avatar is not None:
        avatar.file.seek(0)
        avatar_bytes = await avatar.read()
        extension = _resolve_avatar_extension(avatar)
        object_key = f"avatars/{target_user.id}_avatar{extension}"

        try:
            await s3_client.upload_file(object_key, avatar_bytes)
            raw_url = s3_client.get_file_url(object_key)
            avatar_url = await raw_url if hasattr(raw_url, "__await__") else raw_url
        except BaseS3Error as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to upload avatar. Please try again later.",
            ) from exc

    first_name_value = required_first_name.strip().lower()
    last_name_value = required_last_name.strip().lower()
    gender_value = GenderEnum(required_gender.strip().lower())

    profile = UserProfileModel(
        user_id=target_user.id,
        first_name=first_name_value,
        last_name=last_name_value,
        gender=gender_value,
        date_of_birth=date_of_birth,
        info=cleaned_info,
        avatar=object_key,
    )
    db.add(profile)
    try:
        await db.commit()
        await db.refresh(profile)
    except Exception:
        await db.rollback()
        if object_key is not None:
            await _cleanup_s3_object(s3_client, object_key)
        raise

    return ProfileResponseSchema(
        id=profile.id,
        user_id=profile.user_id,
        first_name=profile.first_name,
        last_name=profile.last_name,
        gender=profile.gender,
        date_of_birth=profile.date_of_birth,
        info=profile.info,
        avatar=avatar_url,
    )
