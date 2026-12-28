from io import BytesIO
from typing import Annotated

from PIL import Image

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    status,
)
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from config import get_jwt_auth_manager, get_s3_storage_client
from database import (
    UserGroupEnum,
    UserModel,
    UserProfileModel,
    get_db,
)
from exceptions import BaseS3Error, BaseSecurityError
from schemas.profiles import ProfileCreateSchema, ProfileResponseSchema
from security.http import get_token
from security.interfaces import JWTAuthManagerInterface
from storages import S3StorageInterface

router = APIRouter()

DBSession = Annotated[AsyncSession, Depends(get_db)]
Token = Annotated[str, Depends(get_token)]
JWTManager = Annotated[
    JWTAuthManagerInterface,
    Depends(get_jwt_auth_manager),
]
S3Client = Annotated[
    S3StorageInterface,
    Depends(get_s3_storage_client),
]


@router.post(
    "/users/{user_id}/profile/",
    response_model=ProfileResponseSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_profile(
    user_id: int,
    db: DBSession,
    token: Token,
    jwt_manager: JWTManager,
    s3_client: S3Client,
    first_name: str = Form(...),
    last_name: str = Form(...),
    gender: str = Form(...),
    date_of_birth: str = Form(...),
    info: str = Form(default=""),
    avatar: UploadFile = File(...),
):
    try:
        token_data = jwt_manager.decode_access_token(token)
    except BaseSecurityError as exc:
        raise HTTPException(
            status_code=401,
            detail=str(exc),
        ) from exc

    current_user_id = token_data.get("user_id")

    if not isinstance(current_user_id, int):
        raise HTTPException(
            status_code=401,
            detail="Invalid token.",
        )

    current_user = await db.scalar(
        select(UserModel)
        .options(joinedload(UserModel.group))
        .where(UserModel.id == current_user_id)
    )

    if current_user is None or not current_user.is_active:
        raise HTTPException(
            status_code=401,
            detail="User not found or not active.",
        )

    if (
        current_user.id != user_id
        and current_user.group.name != UserGroupEnum.ADMIN
    ):
        raise HTTPException(
            status_code=403,
            detail="You don't have permission to edit this profile.",
        )

    user = await db.get(UserModel, user_id)

    if user is None or not user.is_active:
        raise HTTPException(
            status_code=401,
            detail="User not found or not active.",
        )

    existing_profile = await db.scalar(
        select(UserProfileModel).where(UserProfileModel.user_id == user_id)
    )

    if existing_profile is not None:
        raise HTTPException(
            status_code=400,
            detail="User already has a profile.",
        )

    try:
        payload = ProfileCreateSchema(
            first_name=first_name,
            last_name=last_name,
            gender=gender,
            date_of_birth=date_of_birth,
            info=info,
            avatar=avatar,
        )
    except ValidationError as exc:
        errors = exc.errors(
            include_input=False,
            include_context=False,
            include_url=False,
        )
        raise RequestValidationError(errors) from exc

    file_data = await payload.avatar.read()
    with Image.open(BytesIO(file_data)) as image:
        extension = "png" if image.format == "PNG" else "jpg"
    file_name = f"avatars/{user_id}_avatar.{extension}"

    try:
        await s3_client.upload_file(file_name, file_data)
        avatar_url = await s3_client.get_file_url(file_name)
    except BaseS3Error as exc:
        raise HTTPException(
            status_code=500,
            detail="Failed to upload avatar. Please try again later.",
        ) from exc

    profile = UserProfileModel(
        user_id=user_id,
        first_name=payload.first_name.lower(),
        last_name=payload.last_name.lower(),
        gender=payload.gender,
        date_of_birth=payload.date_of_birth,
        info=payload.info,
        avatar=file_name,
    )

    db.add(profile)
    await db.commit()
    await db.refresh(profile)

    return {
        "id": profile.id,
        "user_id": profile.user_id,
        "first_name": profile.first_name,
        "last_name": profile.last_name,
        "gender": profile.gender,
        "date_of_birth": profile.date_of_birth,
        "info": profile.info,
        "avatar": avatar_url,
    }
