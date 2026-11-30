from fastapi import APIRouter, status, HTTPException, Request, Depends
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from config import get_jwt_auth_manager, get_settings, BaseAppSettings, get_s3_storage_client
from database import get_db
from database.models.accounts import UserModel, UserProfileModel, UserGroupEnum
from exceptions import BaseSecurityError, BaseS3Error
from schemas.profiles import ProfileRequestSchema, ProfileResponseSchema
from security.http import get_token
from security.interfaces import JWTAuthManagerInterface
from storages import S3StorageInterface

router = APIRouter()


@router.post(
    "/users/{user_id}/profile/",
    response_model=ProfileResponseSchema,
    status_code=status.HTTP_201_CREATED,
    summary="Create User Profile",
    description=(
        "Create a profile for the specified user. "
        "Requires a valid Bearer token, an active user account, "
        "and permissions for the target user."
    ),
    responses={
        400: {
            "description": "Bad Request – The user already has a profile.",
            "content": {
                "application/json": {
                    "examples": {
                        "profile_already_exists": {
                            "summary": "Profile Already Exists",
                            "value": {
                                "detail": "User already has a profile."
                            },
                        }
                    }
                }
            },
        },
        401: {
            "description": (
                "Unauthorized – Missing, invalid, or expired token, "
                "or the user is not found or not active."
            ),
            "content": {
                "application/json": {
                    "examples": {
                        "missing_token": {
                            "summary": "Missing Token",
                            "value": {
                                "detail": "Authorization header is missing"
                            },
                        },
                        "invalid_token_format": {
                            "summary": "Invalid Token Format",
                            "value": {
                                "detail": (
                                    "Invalid Authorization header format. "
                                    "Expected 'Bearer <token>'"
                                )
                            },
                        },
                        "expired_token": {
                            "summary": "Expired Token",
                            "value": {
                                "detail": "Token has expired."
                            },
                        },
                        "user_not_found_or_inactive": {
                            "summary": "User Not Found or Inactive",
                            "value": {
                                "detail": "User not found or not active."
                            },
                        },
                    }
                }
            },
        },
        403: {
            "description": (
                "Forbidden – Attempt to create a profile for another "
                "user without sufficient permissions."
            ),
            "content": {
                "application/json": {
                    "examples": {
                        "forbidden_profile_creation": {
                            "summary": "Forbidden",
                            "value": {
                                "detail": (
                                    "You don't have permission to edit "
                                    "this profile."
                                )
                            },
                        }
                    }
                }
            },
        },
        500: {
            "description": (
                "Internal Server Error – Failed to upload user avatar."
            ),
            "content": {
                "application/json": {
                    "examples": {
                        "avatar_upload_failed": {
                            "summary": "Avatar Upload Failed",
                            "value": {
                                "detail": (
                                    "Failed to upload avatar. Please try "
                                    "again later."
                                )
                            },
                        }
                    }
                }
            },
        },
    },
)
async def create_profile(
    user_id: int,
    profile_data: ProfileRequestSchema = Depends(ProfileRequestSchema.form),
    db: AsyncSession = Depends(get_db),
    token: str = Depends(get_token),
    jwt_manager: JWTAuthManagerInterface = Depends(get_jwt_auth_manager),
    s3_client: S3StorageInterface = Depends(get_s3_storage_client)
):
    try:
        decoded_token = jwt_manager.decode_access_token(token)
        decoded_user_id = decoded_token.get("user_id")
    except BaseSecurityError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(error)
        )

    stmt_user = (
        select(UserModel)
        .options(
            joinedload(UserModel.group),
        )
        .where(UserModel.id == decoded_user_id)
    )
    result_user = await db.execute(stmt_user)
    db_user = result_user.scalar_one_or_none()

    if not db_user or not db_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or not active."
        )

    if db_user.id != user_id and not db_user.has_group(UserGroupEnum.ADMIN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to edit this profile."
        )

    stmt_user_from_request = (
        select(UserModel)
        .options(joinedload(UserModel.profile))
        .where(UserModel.id == user_id)
    )
    result_user_from_request = await db.execute(stmt_user_from_request)
    db_user_from_request = result_user_from_request.scalar_one_or_none()

    if not db_user_from_request or not db_user_from_request.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or not active."
        )

    if db_user_from_request.profile:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User already has a profile."
        )

    try:
        filename = f"avatars/{user_id}_{profile_data.avatar.filename}"
        file = await profile_data.avatar.read()
        await s3_client.upload_file(filename, file)
        file_url = await s3_client.get_file_url(filename)
    except BaseS3Error:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to upload avatar. Please try again later."
        )

    try:
        user_profile = UserProfileModel(
            first_name=profile_data.first_name,
            last_name=profile_data.last_name,
            avatar=filename,
            gender=profile_data.gender,
            date_of_birth=profile_data.date_of_birth,
            info=profile_data.info,
            user_id=user_id
        )
        db.add(user_profile)
        await db.commit()
        await db.refresh(user_profile)
    except SQLAlchemyError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while creating the profile."
        )
    else:
        return ProfileResponseSchema(
            id=user_profile.id,
            first_name=user_profile.first_name,
            last_name=user_profile.last_name,
            avatar=file_url,
            gender=user_profile.gender,
            date_of_birth=user_profile.date_of_birth,
            info=user_profile.info,
            user_id=user_profile.user_id
        )
