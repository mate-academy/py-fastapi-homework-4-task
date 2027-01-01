from datetime import date
from io import BytesIO
import re

from fastapi import UploadFile
from PIL import Image, UnidentifiedImageError

from database.models.accounts import GenderEnum

ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG"}
MAX_IMAGE_SIZE_BYTES = 1 * 1024 * 1024


def validate_name(name: str | None) -> None:
    if name is None:
        raise ValueError("Name is required")
    cleaned = name.strip()
    if not cleaned or re.fullmatch(r"[A-Za-z]+", cleaned) is None:
        raise ValueError(f"{name} contains non-english letters")


def validate_image(avatar: UploadFile | None) -> None:
    if avatar is None:
        return

    if avatar.size is not None and avatar.size > MAX_IMAGE_SIZE_BYTES:
        raise ValueError("Image size exceeds 1 MB")

    contents = avatar.file.read()
    try:
        if not contents:
            raise ValueError("Image file is empty")
        if len(contents) > MAX_IMAGE_SIZE_BYTES:
            raise ValueError("Image size exceeds 1 MB")

        try:
            with Image.open(BytesIO(contents)) as image:
                image.verify()
                image_format = (image.format or "").upper()
        except (UnidentifiedImageError, OSError) as exc:
            raise ValueError("Invalid image format") from exc

        if image_format not in ALLOWED_IMAGE_FORMATS:
            allowed = ", ".join(sorted(ALLOWED_IMAGE_FORMATS))
            raise ValueError(
                f"Unsupported image format: {image_format}. "
                f"Use one of next: {allowed}"
            )
    finally:
        avatar.file.seek(0)


def validate_gender(gender: str | None) -> None:
    allowed_values = {item.value for item in GenderEnum}
    if gender is None:
        raise ValueError(
            f"Gender must be one of: {', '.join(sorted(allowed_values))}"
        )
    normalized = gender.strip().lower()
    if normalized not in allowed_values:
        raise ValueError(
            f"Gender must be one of: {', '.join(sorted(allowed_values))}"
        )


def validate_birth_date(birth_date: date | None) -> None:
    if birth_date is None:
        raise ValueError("Birth date is required")

    today = date.today()
    if birth_date > today:
        raise ValueError("Invalid birth date - date cannot be in the future.")

    if birth_date.year <= 1900:
        raise ValueError("Invalid birth date - year must be greater than 1900.")

    try:
        eighteenth_birthday = birth_date.replace(year=birth_date.year + 18)
    except ValueError:
        eighteenth_birthday = birth_date.replace(
            year=birth_date.year + 18, day=28
        )

    if today < eighteenth_birthday:
        raise ValueError("You must be at least 18 years old to register.")
