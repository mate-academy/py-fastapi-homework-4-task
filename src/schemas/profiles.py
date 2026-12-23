from datetime import date

from fastapi import UploadFile, Form, File, HTTPException
from pydantic import BaseModel, field_validator, HttpUrl

from validation import (
    validate_name,
    validate_image,
    validate_gender,
    validate_birth_date
)


class ProfileValidationRequestSchema(BaseModel):
    first_name: str
    last_name: str

    @field_validator("first_name", "last_name")
    @classmethod
    def validate_names(cls, value: str) -> str:
        validate_name(value)
        return value.lower()

    gender: str

    @field_validator("gender")
    @classmethod
    def validate_genders(cls, value: str) -> str:
        validate_gender(value)
        return value

    date_of_birth: date

    @field_validator("date_of_birth")
    @classmethod
    def validate_age(cls, value: date) -> date:
        validate_birth_date(value)
        return value

    info: str

    @field_validator("info")
    @classmethod
    def validate_info(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Info cannot be empty or contain only whitespace")
        return value

    avatar: UploadFile

    @field_validator("avatar")
    @classmethod
    def validate_avatar(cls, value: UploadFile) -> UploadFile:
        validate_image(value)
        return value


class ProfileResponseSchema(BaseModel):
    id: int
    user_id: int
    first_name: str
    last_name: str
    gender: str
    date_of_birth: date
    info: str
    avatar: str
