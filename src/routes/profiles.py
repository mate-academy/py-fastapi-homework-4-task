from datetime import date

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
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from config.dependencies import (
    get_jwt_auth_manager,
    get_s3_storage_client,
)
from database import (
    UserGroupEnum,
    UserModel,
    UserProfileModel,
    get_db,
)
from database.models.accounts import GenderEnum
from exceptions import (
    BaseSecurityError,
    S3ConnectionError,
    S3FileUploadError,
)
from schemas.profiles import (
    ProfileCreateSchema,
    ProfileResponseSchema,
)
from security.http import get_token
from security.interfaces import JWTAuthManagerInterface
from storages import S3StorageInterface


router = APIRouter()


async def get_current_user(
    token: str = Depends(get_token),
    jwt_manager: JWTAuthManagerInterface = Depends(
        get_jwt_auth_manager
    ),
    db: AsyncSession = Depends(get_db),
) -> UserModel:
    try:
        jwt_manager.verify_access_token_or_raise(token)
        payload = jwt_manager.decode_access_token(token)

        raw_user_id = (
            payload.get("user_id")
            or payload.get("sub")
        )
        user_id = int(raw_user_id)

    except BaseSecurityError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc

    except (TypeError, ValueError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token.",
        ) from exc

    user = await db.scalar(
        select(UserModel)
        .options(joinedload(UserModel.group))
        .where(UserModel.id == user_id)
    )

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found.",
        )

    return user


@router.post(
    "/users/{user_id}/profile/",
    response_model=ProfileResponseSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_user_profile(
    user_id: int,
    first_name: str = Form(...),
    last_name: str = Form(...),
    gender: str = Form(...),
    date_of_birth: date = Form(...),
    info: str = Form(...),
    avatar: UploadFile = File(...),
    current_user: UserModel = Depends(get_current_user),
    s3_client: S3StorageInterface = Depends(
        get_s3_storage_client
    ),
    db: AsyncSession = Depends(get_db),
) -> ProfileResponseSchema:
    is_admin = (
        current_user.group is not None
        and current_user.has_group(UserGroupEnum.ADMIN)
    )

    if current_user.id != user_id and not is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "You don't have permission to edit this profile."
            ),
        )

    target_user = await db.scalar(
        select(UserModel).where(
            UserModel.id == user_id
        )
    )

    if not target_user or not target_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or not active.",
        )

    existing_profile = await db.scalar(
        select(UserProfileModel).where(
            UserProfileModel.user_id == user_id
        )
    )

    if existing_profile:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User already has a profile.",
        )

    try:
        profile_data = ProfileCreateSchema(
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
            detail=jsonable_encoder(exc.errors()),
        ) from exc

    extension = (
        avatar.filename.rsplit(".", 1)[-1].lower()
        if avatar.filename and "." in avatar.filename
        else "jpg"
    )

    avatar_key = f"avatars/{user_id}_avatar.{extension}"

    try:
        file_bytes = await avatar.read()

        await s3_client.upload_file(
            file_name=avatar_key,
            file_data=file_bytes,
        )

        avatar_url = await s3_client.get_file_url(
            avatar_key
        )

    except (S3ConnectionError, S3FileUploadError) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to upload avatar. Please try again later."
            ),
        ) from exc

    new_profile = UserProfileModel(
        user_id=user_id,
        first_name=profile_data.first_name,
        last_name=profile_data.last_name,
        gender=GenderEnum(profile_data.gender),
        date_of_birth=profile_data.date_of_birth,
        info=profile_data.info,
        avatar=avatar_key,
    )

    try:
        db.add(new_profile)

        await db.commit()
        await db.refresh(new_profile)

    except SQLAlchemyError as exc:
        await db.rollback()

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "An error occurred while creating the profile."
            ),
        ) from exc

    return ProfileResponseSchema(
        id=new_profile.id,
        user_id=new_profile.user_id,
        first_name=new_profile.first_name,
        last_name=new_profile.last_name,
        gender=new_profile.gender.value,
        date_of_birth=new_profile.date_of_birth,
        info=new_profile.info,
        avatar=avatar_url,
    )
