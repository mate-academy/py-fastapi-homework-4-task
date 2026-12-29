import asyncio
import base64
import quopri

from bs4 import BeautifulSoup
from email_validator import EmailNotValidError, validate_email
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import joinedload
from validators import url as validate_url

from database import (
    ActivationTokenModel,
    PasswordResetTokenModel,
    RefreshTokenModel,
    UserModel,
)


def _decode_part_body(body: str, headers: dict[str, list[str]]) -> str:
    transfer_encoding = (
        headers.get("content-transfer-encoding", [""])[0]
        .strip()
        .lower()
    )

    if transfer_encoding == "base64":
        compact = "".join(body.splitlines())
        return base64.b64decode(compact).decode("utf-8", errors="replace")

    if transfer_encoding == "quoted-printable":
        return quopri.decodestring(body.encode("utf-8")).decode(
            "utf-8", errors="replace"
        )

    return body


def _find_html_in_mime(mime: dict) -> str | None:
    headers = {
        k.lower(): v for k, v in mime.get("Headers", {}).items()
    }
    content_type = headers.get("content-type", [""])[0].strip().lower()
    body = mime.get("Body", "")

    if "text/html" in content_type and body:
        return _decode_part_body(body, headers)

    for part in mime.get("Parts") or []:
        if isinstance(part, dict):
            found = _find_html_in_mime(part)
            if found is not None:
                return found

    return None


def _extract_email_html(email: dict) -> str:
    content = email.get("Content", {})
    headers = {k.lower(): v for k, v in content.get("Headers", {}).items()}

    mime = email.get("MIME")
    if isinstance(mime, dict):
        html_from_mime = _find_html_in_mime(mime)
        if html_from_mime is not None:
            return html_from_mime

    body = content.get("Body", "")
    return _decode_part_body(body, headers)


async def _wait_for_mailhog_email(
    settings,
    recipient: str,
    expected_subject: str,
    timeout: float = 5.0,
    interval: float = 0.25,
) -> dict:
    mailhog_url = (
        f"http://{settings.EMAIL_HOST}:{settings.MAILHOG_API_PORT}"
        "/api/v2/messages"
    )
    deadline = asyncio.get_running_loop().time() + timeout
    last_status: int | None = None
    last_items: list[dict] = []

    async with httpx.AsyncClient() as client:
        while True:
            response = await client.get(mailhog_url)
            last_status = response.status_code
            if response.status_code == 200:
                items = response.json().get("items", [])
                last_items = items

                for message in items:
                    headers = message.get("Content", {}).get("Headers", {})
                    recipients = headers.get("To", [])
                    subjects = headers.get("Subject", [])
                    if recipient in recipients and expected_subject in subjects:
                        return message

            if asyncio.get_running_loop().time() >= deadline:
                break

            await asyncio.sleep(interval)

    pytest.fail(
        f"Email to '{recipient}' with subject '{expected_subject}' "
        f"not found in MailHog within {timeout}s "
        f"(last_status={last_status}, items_count={len(last_items)})."
    )


def _assert_email_template(email_data: dict, expected_email: str) -> None:
    email_html = _extract_email_html(email_data)
    soup = BeautifulSoup(email_html, "html.parser")

    email_element = soup.find("strong", id="email")
    assert email_element is not None, (
        "Email element with id 'email' not found!"
    )
    try:
        validate_email(email_element.text)
    except EmailNotValidError as e:
        pytest.fail(
            f"The email link {email_element.text} is not valid: {e}"
        )
    assert email_element.text == expected_email, (
        "Email content does not match!"
    )

    link_element = soup.find("a", id="link")
    assert link_element is not None, (
        "Link element with id 'link' not found!"
    )
    link_url = link_element["href"]
    assert validate_url(link_url), f"The URL '{link_url}' is not valid!"


@pytest.mark.e2e
@pytest.mark.order(1)
@pytest.mark.asyncio
async def test_registration(
    e2e_client,
    reset_db_once_for_e2e,
    settings,
    seed_user_groups,
    e2e_db_session,
):
    user_data = {
        "email": "test@mate.com",
        "password": "StrongPassword123!",
    }

    response = await e2e_client.post(
        "/api/v1/accounts/register/", json=user_data
    )
    assert response.status_code == 201, (
        f"Expected 201, got {response.status_code}"
    )
    response_data = response.json()
    assert response_data["email"] == user_data["email"]

    email = await _wait_for_mailhog_email(
        settings=settings,
        recipient=user_data["email"],
        expected_subject="Account Activation",
    )

    await e2e_db_session.commit()
    e2e_db_session.expire_all()

    _assert_email_template(email, user_data["email"])


@pytest.mark.e2e
@pytest.mark.order(2)
@pytest.mark.asyncio
async def test_account_activation(e2e_client, settings, e2e_db_session):
    user_email = "test@mate.com"

    stmt = (
        select(ActivationTokenModel)
        .join(UserModel)
        .where(UserModel.email == user_email)
    )
    result = await e2e_db_session.execute(stmt)
    activation_token_record = result.scalars().first()
    assert activation_token_record, (
        f"Activation token for email {user_email} not found!"
    )
    token_value = activation_token_record.token

    activation_url = "/api/v1/accounts/activate/"
    response = await e2e_client.post(
        activation_url, json={"email": user_email, "token": token_value}
    )
    assert response.status_code == 200, (
        f"Expected status code 200, got {response.status_code}"
    )
    response_data = response.json()
    assert response_data["message"] == (
        "User account activated successfully."
    ), "Unexpected activation message!"

    e2e_db_session.expire_all()

    stmt_user = select(UserModel).where(UserModel.email == user_email)
    result_user = await e2e_db_session.execute(stmt_user)
    activated_user = result_user.scalars().first()
    assert activated_user is not None, f"User {user_email} not found!"
    assert activated_user.is_active, f"User {user_email} is not active!"

    email = await _wait_for_mailhog_email(
        settings=settings,
        recipient=user_email,
        expected_subject="Account Activated Successfully",
    )
    _assert_email_template(email, user_email)


@pytest.mark.e2e
@pytest.mark.order(3)
@pytest.mark.asyncio
async def test_user_login(e2e_client, e2e_db_session):
    user_data = {
        "email": "test@mate.com",
        "password": "StrongPassword123!",
    }

    login_url = "/api/v1/accounts/login/"
    response = await e2e_client.post(login_url, json=user_data)

    assert response.status_code == 201, (
        f"Expected status code 201, got {response.status_code}"
    )
    response_data = response.json()

    assert "access_token" in response_data, (
        "Access token is missing in the response!"
    )
    assert "refresh_token" in response_data, (
        "Refresh token is missing in the response!"
    )

    refresh_token = response_data["refresh_token"]

    stmt = (
        select(RefreshTokenModel)
        .options(joinedload(RefreshTokenModel.user))
        .where(RefreshTokenModel.token == refresh_token)
    )
    result = await e2e_db_session.execute(stmt)
    stored_token = result.scalars().first()

    assert stored_token is not None, (
        "Refresh token was not stored in the database!"
    )
    assert stored_token.user.email == user_data["email"], (
        "Refresh token is linked to the wrong user!"
    )


@pytest.mark.e2e
@pytest.mark.order(4)
@pytest.mark.asyncio
async def test_request_password_reset(e2e_client, e2e_db_session, settings):
    user_email = "test@mate.com"
    reset_url = "/api/v1/accounts/password-reset/request/"

    response = await e2e_client.post(reset_url, json={"email": user_email})
    assert response.status_code == 200, (
        f"Expected status code 200, got {response.status_code}"
    )
    response_data = response.json()
    assert response_data["message"] == (
        "If you are registered, you will receive an email with instructions."
    )

    stmt = (
        select(PasswordResetTokenModel)
        .join(UserModel)
        .where(UserModel.email == user_email)
    )
    result = await e2e_db_session.execute(stmt)
    reset_token = result.scalars().first()
    assert reset_token, (
        f"Password reset token for email {user_email} was not created!"
    )

    email_data = await _wait_for_mailhog_email(
        settings=settings,
        recipient=user_email,
        expected_subject="Password Reset Request",
    )
    _assert_email_template(email_data, user_email)


@pytest.mark.e2e
@pytest.mark.order(5)
@pytest.mark.asyncio
async def test_reset_password(e2e_client, e2e_db_session, settings):
    user_email = "test@mate.com"
    new_password = "NewSecurePassword123!"

    stmt = (
        select(PasswordResetTokenModel)
        .join(UserModel)
        .where(UserModel.email == user_email)
    )
    result = await e2e_db_session.execute(stmt)
    reset_token_record = result.scalars().first()

    assert reset_token_record, (
        f"Password reset token for email {user_email} was not found!"
    )
    reset_token = reset_token_record.token
    reset_user_id = reset_token_record.user_id

    reset_url = "/api/v1/accounts/reset-password/complete/"
    response = await e2e_client.post(
        reset_url,
        json={
            "email": user_email,
            "password": new_password,
            "token": reset_token,
        },
    )

    assert response.status_code == 200, (
        f"Expected status code 200, got {response.status_code}"
    )
    response_data = response.json()
    assert response_data["message"] == "Password reset successfully.", (
        "Unexpected password reset message!"
    )

    e2e_db_session.expire_all()

    stmt_deleted = select(PasswordResetTokenModel).where(
        PasswordResetTokenModel.user_id == reset_user_id
    )
    deleted_result = await e2e_db_session.execute(stmt_deleted)
    deleted_token = deleted_result.scalars().first()
    assert deleted_token is None, (
        "Password reset token was not deleted after use!"
    )

    stmt_user = select(UserModel).where(UserModel.email == user_email)
    user_result = await e2e_db_session.execute(stmt_user)
    updated_user = user_result.scalars().first()
    assert updated_user is not None, (
        f"User with email {user_email} not found!"
    )
    assert updated_user.verify_password(new_password), (
        "Password was not updated successfully!"
    )

    email_data = await _wait_for_mailhog_email(
        settings=settings,
        recipient=user_email,
        expected_subject="Your Password Has Been Successfully Reset",
    )
    _assert_email_template(email_data, user_email)


@pytest.mark.e2e
@pytest.mark.order(6)
@pytest.mark.asyncio
async def test_user_login_with_new_password(e2e_client, e2e_db_session):
    user_data = {
        "email": "test@mate.com",
        "password": "NewSecurePassword123!",
    }

    login_url = "/api/v1/accounts/login/"
    response = await e2e_client.post(login_url, json=user_data)
    assert response.status_code == 201, (
        f"Expected status code 201, got {response.status_code}"
    )

    response_data = response.json()
    assert "access_token" in response_data, (
        "Access token is missing in response!"
    )
    assert "refresh_token" in response_data, (
        "Refresh token is missing in response!"
    )

    refresh_token = response_data["refresh_token"]

    stmt = (
        select(RefreshTokenModel)
        .options(joinedload(RefreshTokenModel.user))
        .where(RefreshTokenModel.token == refresh_token)
    )
    result = await e2e_db_session.execute(stmt)
    stored_token = result.scalars().first()

    assert stored_token is not None, (
        "Refresh token was not stored in the database!"
    )
    assert stored_token.user.email == user_data["email"], (
        "Refresh token is linked to the wrong user!"
    )
