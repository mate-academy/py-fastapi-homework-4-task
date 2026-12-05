import datetime
from typing import Annotated

from fastapi import UploadFile, Form, File, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import (
    BaseModel,
    field_validator,
    HttpUrl,
    Field,
    ValidationError,
    ConfigDict,
)

from validation import (
    validate_name,
    validate_image,
    validate_gender,
    validate_birth_date,
)


class ProfileBase(BaseModel):
    first_name: str = Field(max_length=100)
    last_name: str = Field(max_length=100)
    gender: str
    date_of_birth: datetime.date
    info: str

    @field_validator("first_name", "last_name", mode="after")
    @classmethod
    def first_name_must_contain_eng_letters(cls, name: str) -> str:
        validate_name(name)
        return name.strip().lower()

    @field_validator("gender", mode="after")
    @classmethod
    def gender_must_be_in_enum(cls, gender: str) -> str:
        validate_gender(gender)
        return gender

    @field_validator("date_of_birth", mode="after")
    @classmethod
    def date_of_birth_proper_value(cls, date: datetime.date) -> datetime.date:
        validate_birth_date(date)
        return date

    @field_validator("info", mode="after")
    @classmethod
    def info_must_be_filled_out(cls, info: str) -> str:
        if len(info.strip()) == 0:
            raise ValueError("Info field cannot be empty or contain only spaces.")

        return info


class ProfileCreateWithAvatar(ProfileBase):
    avatar: UploadFile

    @field_validator("avatar", mode="after")
    @classmethod
    def avatar_must_be_proper_value(cls, avatar: UploadFile) -> UploadFile:
        validate_image(avatar)
        return avatar

    @classmethod
    def as_schema(
        cls,
        first_name: Annotated[str, Form()],
        last_name: Annotated[str, Form()],
        gender: Annotated[str, Form()],
        date_of_birth: Annotated[datetime.date, Form()],
        info: Annotated[str, Form()],
        avatar: Annotated[UploadFile, File()],
    ) -> ProfileBase:
        try:
            return cls(
                first_name=first_name,
                last_name=last_name,
                gender=gender,
                date_of_birth=date_of_birth,
                info=info,
                avatar=avatar,
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=jsonable_encoder(exc.errors()))


class ProfileResponseSchema(ProfileBase):
    id: int
    user_id: int
    avatar: str

    model_config = ConfigDict(from_attributes=True)
