from datetime import date
from typing import Optional

from fastapi import File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from validation import (
    validate_birth_date,
    validate_gender,
    validate_image,
    validate_name,
)


class ProfileBaseSchema(BaseModel):
    first_name: str = Field(..., min_length=1, max_length=100)
    last_name: str = Field(..., min_length=1, max_length=100)
    gender: str
    date_of_birth: date
    info: str = Field(..., min_length=1, max_length=1000)

    @field_validator("first_name", "last_name")
    @classmethod
    def check_name(cls, value: str) -> str:
        validate_name(value)
        return value.strip().lower()

    @field_validator("gender")
    @classmethod
    def check_gender(cls, value: str) -> str:
        validate_gender(value)
        return value.strip().lower()

    @field_validator("date_of_birth")
    @classmethod
    def check_birth_date(cls, value: date) -> date:
        validate_birth_date(value)
        return value

    @field_validator("info")
    @classmethod
    def check_info(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Info must not be empty.")
        return cleaned


class ProfileCreateSchema(ProfileBaseSchema):
    pass


class ProfileUpdateSchema(BaseModel):
    first_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    last_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    gender: Optional[str] = None
    date_of_birth: Optional[date] = None
    info: Optional[str] = Field(default=None, min_length=1, max_length=1000)
    avatar: Optional[HttpUrl] = None

    @field_validator("first_name", "last_name")
    @classmethod
    def check_optional_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        validate_name(value)
        return value.strip().lower()

    @field_validator("gender")
    @classmethod
    def check_optional_gender(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        validate_gender(value)
        return value.strip().lower()

    @field_validator("date_of_birth")
    @classmethod
    def check_optional_birth_date(cls, value: Optional[date]) -> Optional[date]:
        if value is None:
            return None
        validate_birth_date(value)
        return value


class ProfileResponseSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    first_name: str
    last_name: str
    gender: str
    date_of_birth: date
    info: str
    avatar: Optional[HttpUrl] = None


class ProfileCreateForm:
    """Зручна обгортка для multipart/form-data у FastAPI-роуті."""

    def __init__(
        self,
        first_name: Optional[str] = Form(default=None),
        last_name: Optional[str] = Form(default=None),
        gender: Optional[str] = Form(default=None),
        date_of_birth: Optional[date] = Form(default=None),
        info: Optional[str] = Form(default=None),
        avatar: Optional[UploadFile] = File(default=None),
    ) -> None:
        self.first_name = first_name
        self.last_name = last_name
        self.gender = gender
        self.date_of_birth = date_of_birth
        self.info = info
        self.avatar = avatar

    async def validate_and_build(self) -> tuple[ProfileCreateSchema, Optional[UploadFile]]:
        if self.date_of_birth is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Birth date is required",
            )

        try:
            schema = ProfileCreateSchema(
                first_name=self.first_name or "",
                last_name=self.last_name or "",
                gender=self.gender or "",
                date_of_birth=self.date_of_birth,
                info=self.info or "",
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

        try:
            validate_image(self.avatar)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

        return schema, self.avatar
