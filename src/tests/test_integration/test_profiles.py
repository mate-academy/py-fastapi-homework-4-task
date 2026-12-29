from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import patch

from PIL import Image
import pytest
from sqlalchemy import func, select

from database import UserModel, UserProfileModel
from database.models.accounts import GenderEnum
from exceptions import S3FileUploadError


@pytest.mark.asyncio
@pytest.mark.unit
async def test_create_user_profile_with_fake_s3(
    db_session, seed_user_groups, reset_db, jwt_manager, s3_storage_fake, client
):
    user = UserModel.create(
        email="test@mate.com", raw_password="TestPassword123!", group_id=1
    )
    user.is_active = True
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    access_token = jwt_manager.create_access_token({"user_id": user.id})

    img = Image.new("RGB", (100, 100), color="blue")
    img_bytes = BytesIO()
    img.save(img_bytes, format="JPEG")
    img_bytes.seek(0)

    avatar_key = f"avatars/{user.id}_avatar.jpg"
    profile_url = f"/api/v1/profiles/users/{user.id}/profile/"
    headers = {"Authorization": f"Bearer {access_token}"}
    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "man"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, "This is a test profile."),
        "avatar": ("avatar.jpg", img_bytes, "image/jpeg"),
    }

    response = await client.post(profile_url, headers=headers, files=files)
    assert response.status_code == 201, (
        f"Expected 201, got {response.status_code}"
    )
    profile_data = response.json()

    assert profile_data["first_name"] == "john"
    assert profile_data["last_name"] == "doe"
    assert profile_data["gender"] == "man"
    assert profile_data["date_of_birth"] == "1990-01-01"
    assert "avatar" in profile_data

    assert avatar_key in s3_storage_fake.storage
    expected_url = f"http://fake-s3.local/{avatar_key}"
    actual_url = await s3_storage_fake.get_file_url(avatar_key)
    assert actual_url == expected_url

    stmt_profile = select(UserProfileModel).where(
        UserProfileModel.user_id == user.id
    )
    result_profile = await db_session.execute(stmt_profile)
    profile_in_db = result_profile.scalars().first()
    assert profile_in_db is not None

    assert profile_in_db.first_name == "john"
    assert profile_in_db.last_name == "doe"
    assert profile_in_db.gender == GenderEnum.MAN
    assert str(profile_in_db.date_of_birth) == "1990-01-01"
    assert profile_in_db.info == "This is a test profile."
    assert profile_in_db.avatar == avatar_key


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize(
    "headers, expected_status, expected_detail",
    [
        (None, 401, "Authorization header is missing"),
        (
            {"Authorization": "Token invalid_token"},
            401,
            "Invalid Authorization header format. Expected 'Bearer <token>'",
        ),
    ],
)
async def test_create_user_profile_invalid_auth(
    client, headers, expected_status, expected_detail
):
    profile_url = "/api/v1/profiles/users/1/profile/"
    response = await client.post(profile_url, headers=headers)
    assert response.status_code == expected_status
    assert response.json()["detail"] == expected_detail


@pytest.mark.asyncio
@pytest.mark.unit
async def test_create_user_profile_expired_token(client, jwt_manager):
    expired_time = datetime.now() - timedelta(days=1)
    with patch("security.token_manager.datetime") as mock_datetime:
        mock_datetime.now.return_value = expired_time
        expired_token = jwt_manager.create_access_token({"user_id": 1})

    profile_url = "/api/v1/profiles/users/1/profile/"
    headers = {"Authorization": f"Bearer {expired_token}"}

    img = Image.new("RGB", (100, 100), color="blue")
    img_bytes = BytesIO()
    img.save(img_bytes, format="JPEG")
    img_bytes.seek(0)

    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "man"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, "Test profile."),
        "avatar": ("avatar.jpg", img_bytes, "image/jpeg"),
    }

    response = await client.post(profile_url, headers=headers, files=files)
    assert response.status_code == 401
    assert response.json()["detail"] == "Token has expired."


@pytest.mark.asyncio
@pytest.mark.unit
async def test_admin_creates_user_profile(
    db_session, seed_user_groups, reset_db, jwt_manager, s3_storage_fake, client
):
    admin_user = UserModel.create(
        email="admin@mate.com", raw_password="AdminPass123!", group_id=3
    )
    admin_user.is_active = True
    db_session.add(admin_user)

    regular_user = UserModel.create(
        email="user@mate.com", raw_password="UserPass123!", group_id=1
    )
    regular_user.is_active = True
    db_session.add(regular_user)

    await db_session.commit()

    stmt = select(UserModel).where(
        UserModel.email.in_(["admin@mate.com", "user@mate.com"])
    )
    result = await db_session.execute(stmt)
    users_dict = {user.email: user for user in result.scalars().all()}
    admin_user = users_dict["admin@mate.com"]
    regular_user = users_dict["user@mate.com"]

    admin_token = jwt_manager.create_access_token({"user_id": admin_user.id})

    img = Image.new("RGB", (100, 100), color="blue")
    img_bytes = BytesIO()
    img.save(img_bytes, format="JPEG")
    img_bytes.seek(0)

    avatar_key = f"avatars/{regular_user.id}_avatar.jpg"
    profile_url = f"/api/v1/profiles/users/{regular_user.id}/profile/"
    headers = {"Authorization": f"Bearer {admin_token}"}
    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "man"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, "Test profile."),
        "avatar": ("avatar.jpg", img_bytes, "image/jpeg"),
    }

    response = await client.post(profile_url, headers=headers, files=files)
    assert response.status_code == 201
    profile_data = response.json()

    assert profile_data["first_name"] == "john"
    assert profile_data["last_name"] == "doe"
    assert profile_data["gender"] == "man"
    assert profile_data["date_of_birth"] == "1990-01-01"
    assert "avatar" in profile_data

    assert avatar_key in s3_storage_fake.storage
    expected_url = f"http://fake-s3.local/{avatar_key}"
    actual_url = await s3_storage_fake.get_file_url(avatar_key)
    assert actual_url == expected_url

    stmt_profile = select(UserProfileModel).where(
        UserProfileModel.user_id == regular_user.id
    )
    result_profile = await db_session.execute(stmt_profile)
    profile_in_db = result_profile.scalars().first()
    assert profile_in_db is not None

    assert profile_in_db.first_name == "john"
    assert profile_in_db.last_name == "doe"
    assert profile_in_db.gender == GenderEnum.MAN
    assert str(profile_in_db.date_of_birth) == "1990-01-01"
    assert profile_in_db.info == "Test profile."
    assert profile_in_db.avatar == avatar_key


@pytest.mark.asyncio
@pytest.mark.unit
async def test_user_cannot_create_another_user_profile(
    db_session, seed_user_groups, reset_db, jwt_manager, s3_storage_fake, client
):
    user_1 = UserModel.create(
        email="user1@mate.com", raw_password="User1Pass123!", group_id=1
    )
    user_1.is_active = True
    db_session.add(user_1)

    user_2 = UserModel.create(
        email="user2@mate.com", raw_password="User2Pass123!", group_id=1
    )
    user_2.is_active = True
    db_session.add(user_2)

    await db_session.commit()

    stmt = select(UserModel).where(
        UserModel.email.in_(["user1@mate.com", "user2@mate.com"])
    )
    result = await db_session.execute(stmt)
    users_dict = {user.email: user for user in result.scalars().all()}
    user_1 = users_dict["user1@mate.com"]
    user_2 = users_dict["user2@mate.com"]

    user_1_token = jwt_manager.create_access_token({"user_id": user_1.id})

    img = Image.new("RGB", (100, 100), color="red")
    img_bytes = BytesIO()
    img.save(img_bytes, format="JPEG")
    img_bytes.seek(0)

    profile_url = f"/api/v1/profiles/users/{user_2.id}/profile/"
    headers = {"Authorization": f"Bearer {user_1_token}"}
    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "man"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, "Attempting unauthorized profile creation."),
        "avatar": ("avatar.jpg", img_bytes, "image/jpeg"),
    }

    response = await client.post(profile_url, headers=headers, files=files)
    assert response.status_code == 403
    assert (
        response.json()["detail"]
        == "You don't have permission to edit this profile."
    )

    stmt_profile = select(UserProfileModel).where(
        UserProfileModel.user_id == user_2.id
    )
    result_profile = await db_session.execute(stmt_profile)
    assert result_profile.scalars().first() is None


@pytest.mark.asyncio
@pytest.mark.unit
async def test_inactive_user_cannot_create_profile(
    db_session, seed_user_groups, reset_db, jwt_manager, s3_storage_fake, client
):
    user = UserModel.create(
        email="test@mate.com", raw_password="TestPassword123!", group_id=1
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    access_token = jwt_manager.create_access_token({"user_id": user.id})

    img = Image.new("RGB", (100, 100), color="gray")
    img_bytes = BytesIO()
    img.save(img_bytes, format="JPEG")
    img_bytes.seek(0)

    profile_url = f"/api/v1/profiles/users/{user.id}/profile/"
    headers = {"Authorization": f"Bearer {access_token}"}
    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "man"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, "Attempting to create a profile while inactive."),
        "avatar": ("avatar.jpg", img_bytes, "image/jpeg"),
    }

    response = await client.post(profile_url, headers=headers, files=files)
    assert response.status_code == 401
    assert response.json()["detail"] == "User not found or not active."

    stmt_profile = select(UserProfileModel).where(
        UserProfileModel.user_id == user.id
    )
    result_profile = await db_session.execute(stmt_profile)
    assert result_profile.scalars().first() is None


@pytest.mark.asyncio
@pytest.mark.unit
async def test_cannot_create_profile_twice(
    db_session, seed_user_groups, reset_db, jwt_manager, s3_storage_fake, client
):
    user = UserModel.create(
        email="test@mate.com", raw_password="TestPassword123!", group_id=1
    )
    user.is_active = True
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    access_token = jwt_manager.create_access_token({"user_id": user.id})

    img = Image.new("RGB", (100, 100), color="blue")
    img_bytes = BytesIO()
    img.save(img_bytes, format="JPEG")
    img_bytes.seek(0)

    profile_url = f"/api/v1/profiles/users/{user.id}/profile/"
    headers = {"Authorization": f"Bearer {access_token}"}
    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "man"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, "This is a test profile."),
        "avatar": ("avatar.jpg", img_bytes, "image/jpeg"),
    }

    response1 = await client.post(profile_url, headers=headers, files=files)
    assert response1.status_code == 201

    response2 = await client.post(profile_url, headers=headers, files=files)
    assert response2.status_code == 400
    assert response2.json()["detail"] == "User already has a profile."

    stmt_count = select(func.count(UserProfileModel.id)).where(
        UserProfileModel.user_id == user.id
    )
    result_count = await db_session.execute(stmt_count)
    assert result_count.scalar_one() == 1


@pytest.mark.asyncio
@pytest.mark.unit
async def test_profile_creation_fails_on_s3_upload_error(
    db_session, seed_user_groups, reset_db, jwt_manager, s3_storage_fake, client
):
    user = UserModel.create(
        email="test@mate.com", raw_password="TestPassword123!", group_id=1
    )
    user.is_active = True
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    access_token = jwt_manager.create_access_token({"user_id": user.id})

    img = Image.new("RGB", (100, 100), color="blue")
    img_bytes = BytesIO()
    img.save(img_bytes, format="JPEG")
    img_bytes.seek(0)

    profile_url = f"/api/v1/profiles/users/{user.id}/profile/"
    headers = {"Authorization": f"Bearer {access_token}"}
    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "man"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, "This is a test profile."),
        "avatar": ("avatar.jpg", img_bytes, "image/jpeg"),
    }

    with patch.object(
        s3_storage_fake,
        "upload_file",
        side_effect=S3FileUploadError("Simulated S3 failure"),
    ):
        response = await client.post(profile_url, headers=headers, files=files)

    assert response.status_code == 500
    assert (
        response.json()["detail"]
        == "Failed to upload avatar. Please try again later."
    )

    stmt_profile = select(UserProfileModel).where(
        UserProfileModel.user_id == user.id
    )
    result_profile = await db_session.execute(stmt_profile)
    assert result_profile.scalars().first() is None


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize(
    "first_name, last_name, expected_error",
    [
        ("John1", "Doe", "John1 contains non-english letters"),
        ("John", "Doe1", "Doe1 contains non-english letters"),
    ],
)
async def test_profile_creation_invalid_name(
    db_session, client, jwt_manager, first_name, last_name, expected_error
):
    user = UserModel.create(
        email="test@mate.com", raw_password="TestPassword123!", group_id=1
    )
    user.is_active = True
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    access_token = jwt_manager.create_access_token({"user_id": user.id})

    profile_url = "/api/v1/profiles/users/1/profile/"
    headers = {"Authorization": f"Bearer {access_token}"}
    files = {
        "first_name": (None, first_name),
        "last_name": (None, last_name),
        "gender": (None, "man"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, "This is a test profile."),
        "avatar": ("avatar.jpg", BytesIO(b"fake_image"), "image/jpeg"),
    }

    response = await client.post(profile_url, headers=headers, files=files)
    assert response.status_code == 422
    assert expected_error in str(response.json())


@pytest.mark.asyncio
@pytest.mark.unit
async def test_profile_creation_invalid_avatar_format(
    db_session, client, jwt_manager
):
    user = UserModel.create(
        email="test@mate.com", raw_password="TestPassword123!", group_id=1
    )
    user.is_active = True
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    access_token = jwt_manager.create_access_token({"user_id": user.id})

    profile_url = "/api/v1/profiles/users/1/profile/"
    headers = {"Authorization": f"Bearer {access_token}"}
    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "man"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, "This is a test profile."),
        "avatar": ("avatar.gif", BytesIO(b"fake_image"), "image/gif"),
    }

    response = await client.post(profile_url, headers=headers, files=files)
    assert response.status_code == 422
    assert "Invalid image format" in str(response.json())


@pytest.mark.asyncio
@pytest.mark.unit
async def test_profile_creation_avatar_too_large(
    db_session, client, jwt_manager
):
    user = UserModel.create(
        email="test@mate.com", raw_password="TestPassword123!", group_id=1
    )
    user.is_active = True
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    access_token = jwt_manager.create_access_token({"user_id": user.id})

    img = Image.new("RGB", (10000, 10000), color="blue")
    img_bytes = BytesIO()
    img.save(img_bytes, format="JPEG")
    img_bytes.seek(0)

    profile_url = "/api/v1/profiles/users/1/profile/"
    headers = {"Authorization": f"Bearer {access_token}"}
    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "man"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, "This is a test profile."),
        "avatar": ("avatar.jpg", img_bytes, "image/jpeg"),
    }

    response = await client.post(profile_url, headers=headers, files=files)
    assert response.status_code == 422
    assert "Image size exceeds 1 MB" in str(response.json())


@pytest.mark.asyncio
@pytest.mark.unit
async def test_profile_creation_invalid_gender(
    db_session, client, jwt_manager
):
    user = UserModel.create(
        email="test@mate.com", raw_password="TestPassword123!", group_id=1
    )
    user.is_active = True
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    access_token = jwt_manager.create_access_token({"user_id": user.id})

    profile_url = "/api/v1/profiles/users/1/profile/"
    headers = {"Authorization": f"Bearer {access_token}"}
    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "other"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, "This is a test profile."),
        "avatar": ("avatar.jpg", BytesIO(b"fake_image"), "image/jpeg"),
    }

    response = await client.post(profile_url, headers=headers, files=files)
    assert response.status_code == 422
    assert "Gender must be one of" in str(response.json())


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize(
    "birth_date, expected_error",
    [
        ("2099-01-01", "Invalid birth date - date cannot be in the future."),
        ("2010-01-01", "You must be at least 18 years old to register."),
    ],
)
async def test_profile_creation_invalid_birth_date(
    db_session, client, jwt_manager, birth_date, expected_error
):
    user = UserModel.create(
        email="test@mate.com", raw_password="TestPassword123!", group_id=1
    )
    user.is_active = True
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    access_token = jwt_manager.create_access_token({"user_id": user.id})

    profile_url = "/api/v1/profiles/users/1/profile/"
    headers = {"Authorization": f"Bearer {access_token}"}
    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "man"),
        "date_of_birth": (None, birth_date),
        "info": (None, "This is a test profile."),
        "avatar": ("avatar.jpg", BytesIO(b"fake_image"), "image/jpeg"),
    }

    response = await client.post(profile_url, headers=headers, files=files)
    assert response.status_code == 422
    assert expected_error in str(response.json())


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize("info_value", ["", "   "])
async def test_profile_creation_empty_info(
    db_session, client, jwt_manager, info_value
):
    user = UserModel.create(
        email="test@mate.com", raw_password="TestPassword123!", group_id=1
    )
    user.is_active = True
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    access_token = jwt_manager.create_access_token({"user_id": user.id})

    profile_url = "/api/v1/profiles/users/1/profile/"
    headers = {"Authorization": f"Bearer {access_token}"}
    files = {
        "first_name": (None, "John"),
        "last_name": (None, "Doe"),
        "gender": (None, "man"),
        "date_of_birth": (None, "1990-01-01"),
        "info": (None, info_value),
        "avatar": ("avatar.jpg", BytesIO(b"fake_image"), "image/jpeg"),
    }

    response = await client.post(profile_url, headers=headers, files=files)
    assert response.status_code == 422
    assert (
        "Info field cannot be empty or contain only spaces."
        in str(response.json())
    )
