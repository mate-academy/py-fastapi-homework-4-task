import os
from datetime import datetime, timezone
from typing import cast
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from fastapi.responses import HTMLResponse
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from config import (
    BaseAppSettings,
    get_accounts_email_notificator,
    get_jwt_auth_manager,
    get_settings,
)
from database import (
    ActivationTokenModel,
    PasswordResetTokenModel,
    RefreshTokenModel,
    UserGroupEnum,
    UserGroupModel,
    UserModel,
    get_db,
)
from exceptions import BaseSecurityError
from notifications import EmailSenderInterface
from schemas import (
    MessageResponseSchema,
    PasswordResetCompleteRequestSchema,
    PasswordResetRequestSchema,
    TokenRefreshRequestSchema,
    TokenRefreshResponseSchema,
    UserActivationRequestSchema,
    UserLoginRequestSchema,
    UserLoginResponseSchema,
    UserRegistrationRequestSchema,
    UserRegistrationResponseSchema,
)
from security.interfaces import JWTAuthManagerInterface

router = APIRouter()

PUBLIC_BASE_URL = os.getenv(
    "PUBLIC_BASE_URL", "http://127.0.0.1:8000"
).rstrip("/")

ACCOUNT_ACTION_PAGE = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Account Action</title>
</head>
<body>
<h1 id="title"></h1>
<form id="action-form">
<p id="email-field" hidden>
<label>
Email:
<input id="email" type="email" autocomplete="username">
</label>
</p>
<p id="password-field" hidden>
<label>
Password:
<input id="password" type="password">
</label>
</p>
<p id="password-help" hidden>
At least 8 characters: an uppercase letter, a lowercase letter,
a digit, and one of the following symbols: @$!%*?&amp;#.
</p>
<button id="submit-button" type="submit">Confirm</button>
</form>
<p id="result" role="status" aria-live="polite"></p>

<script>
const params = new URLSearchParams(window.location.search);
const path = window.location.pathname;
const isReset = path.endsWith('/reset-password/complete/');
const isLogin = path.endsWith('/login/');
const form = document.getElementById('action-form');
const email = document.getElementById('email');
const password = document.getElementById('password');
const result = document.getElementById('result');
const button = document.getElementById('submit-button');

document.getElementById('title').textContent = isLogin
? 'Log in to your account'
: (isReset ? 'Reset password' : 'Activate account');
document.getElementById('email-field').hidden = !isLogin;
document.getElementById('password-field').hidden = !(isReset || isLogin);
document.getElementById('password-help').hidden = !isReset;
email.required = isLogin;
password.required = isReset || isLogin;
password.autocomplete = isLogin ? 'current-password' : 'new-password';
button.textContent = isLogin ? 'Login' : 'Confirm';

if (!isLogin && (!params.get('email') || !params.get('token'))) {
result.textContent = 'The link does not contain an email or token.';
button.disabled = true;
}

function errorMessage(body) {
if (typeof body.detail === 'string') {
return body.detail;
}
if (Array.isArray(body.detail)) {
return body.detail.map(item => {
const field = (item.loc || []).join('.');
return field + ': ' + item.msg;
}).join('; ');
}
return 'The request failed.';
}

form.addEventListener('submit', async (event) => {
event.preventDefault();
const data = isLogin
? {email: email.value.trim(), password: password.value}
: {email: params.get('email'), token: params.get('token')};

if (isReset) {
data.password = password.value;
}

button.disabled = true;
result.textContent = 'Sending a request...';

try {
const response = await fetch(path, {
method: 'POST',
headers: {'Content-Type': 'application/json'},
body: JSON.stringify(data),
cache: 'no-store'
});
const body = await response.json();

if (!response.ok) {
result.textContent = errorMessage(body);
return;
}

result.textContent = isLogin
? 'Login completed. The API returned access_token and refresh_token.'
: body.message;
password.value = '';
form.hidden = true;
} catch (error) {
result.textContent = 'Error communicating with the server. Try again.';
} finally {
button.disabled = false;
}
});
</script>
</body>
</html>
"""


def build_account_link(path: str, **query: str) -> str:
    url = f"{PUBLIC_BASE_URL}/api/v1/accounts/{path.lstrip('/')}"
    if query:
        return f"{url}?{urlencode(query)}"
    return url


def token_has_expired(expires_at: datetime) -> bool:
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= datetime.now(timezone.utc)


@router.get("/activate/", response_class=HTMLResponse, include_in_schema=False)
@router.get(
    "/reset-password/complete/",
    response_class=HTMLResponse,
    include_in_schema=False,
)
@router.get("/login/", response_class=HTMLResponse, include_in_schema=False)
async def account_action_page() -> HTMLResponse:
    return HTMLResponse(
        content=ACCOUNT_ACTION_PAGE,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post(
    "/register/",
    response_model=UserRegistrationResponseSchema,
    summary="Register User",
    status_code=status.HTTP_201_CREATED,
)
async def register_user(
        user_data: UserRegistrationRequestSchema,
        background_tasks: BackgroundTasks,
        email_sender: EmailSenderInterface = Depends(get_accounts_email_notificator),
        db: AsyncSession = Depends(get_db),
) -> UserRegistrationResponseSchema:
    stmt = select(UserModel).where(UserModel.email == user_data.email)
    result = await db.execute(stmt)
    if result.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A user with this email {user_data.email} already exists.",
        )

    stmt = select(UserGroupModel).where(UserGroupModel.name == UserGroupEnum.USER)
    result = await db.execute(stmt)
    user_group = result.scalars().first()
    if not user_group:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Default user group not found.",
        )

    try:
        new_user = UserModel.create(
            email=str(user_data.email),
            raw_password=user_data.password,
            group_id=user_group.id,
        )
        db.add(new_user)
        await db.flush()

        activation_token = ActivationTokenModel(user_id=new_user.id)
        db.add(activation_token)
        await db.flush()
        activation_token_value = activation_token.token

        await db.commit()
        await db.refresh(new_user)
    except SQLAlchemyError as error:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred during user creation.",
        ) from error

    activation_link = build_account_link(
        "activate/",
        email=str(new_user.email),
        token=activation_token_value,
    )
    background_tasks.add_task(
        email_sender.send_activation_email,
        str(new_user.email),
        activation_link,
    )
    return UserRegistrationResponseSchema.model_validate(new_user)


@router.post(
    "/activate/",
    response_model=MessageResponseSchema,
    summary="Activate User Account",
    status_code=status.HTTP_200_OK,
)
async def activate_account(
        activation_data: UserActivationRequestSchema,
        background_tasks: BackgroundTasks,
        email_sender: EmailSenderInterface = Depends(get_accounts_email_notificator),
        db: AsyncSession = Depends(get_db),
) -> MessageResponseSchema:
    stmt = (
        select(ActivationTokenModel)
        .options(joinedload(ActivationTokenModel.user))
        .join(UserModel)
        .where(
            UserModel.email == activation_data.email,
            ActivationTokenModel.token == activation_data.token,
        )
    )
    result = await db.execute(stmt)
    token_record = result.scalars().first()

    if not token_record or token_has_expired(
        cast(datetime, token_record.expires_at)
    ):
        if token_record:
            await db.delete(token_record)
            await db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired activation token.",
        )

    user = token_record.user
    if user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User account is already active.",
        )

    user_email = str(user.email)
    user.is_active = True
    await db.delete(token_record)
    await db.commit()

    background_tasks.add_task(
        email_sender.send_activation_complete_email,
        user_email,
        build_account_link("login/"),
    )
    return MessageResponseSchema(message="User account activated successfully.")


@router.post(
    "/password-reset/request/",
    response_model=MessageResponseSchema,
    summary="Request Password Reset Token",
    status_code=status.HTTP_200_OK,
)
async def request_password_reset_token(
        data: PasswordResetRequestSchema,
        background_tasks: BackgroundTasks,
        email_sender: EmailSenderInterface = Depends(get_accounts_email_notificator),
        db: AsyncSession = Depends(get_db),
) -> MessageResponseSchema:
    message = "If you are registered, you will receive an email with instructions."
    stmt = select(UserModel).filter_by(email=data.email)
    result = await db.execute(stmt)
    user = result.scalars().first()

    if not user or not user.is_active:
        return MessageResponseSchema(message=message)

    user_email = str(user.email)
    await db.execute(
        delete(PasswordResetTokenModel).where(
            PasswordResetTokenModel.user_id == user.id
        )
    )
    reset_token = PasswordResetTokenModel(user_id=cast(int, user.id))
    db.add(reset_token)
    await db.flush()
    reset_token_value = reset_token.token
    await db.commit()

    reset_link = build_account_link(
        "reset-password/complete/",
        email=user_email,
        token=reset_token_value,
    )
    background_tasks.add_task(
        email_sender.send_password_reset_email,
        user_email,
        reset_link,
    )
    return MessageResponseSchema(message=message)


@router.post(
    "/reset-password/complete/",
    response_model=MessageResponseSchema,
    summary="Reset User Password",
    status_code=status.HTTP_200_OK,
)
async def reset_password(
        data: PasswordResetCompleteRequestSchema,
        background_tasks: BackgroundTasks,
        email_sender: EmailSenderInterface = Depends(get_accounts_email_notificator),
        db: AsyncSession = Depends(get_db),
) -> MessageResponseSchema:
    stmt = select(UserModel).filter_by(email=data.email)
    result = await db.execute(stmt)
    user = result.scalars().first()
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid email or token.",
        )

    stmt = select(PasswordResetTokenModel).filter_by(user_id=user.id)
    result = await db.execute(stmt)
    token_record = result.scalars().first()

    if not token_record or token_record.token != data.token:
        if token_record:
            await db.delete(token_record)
            await db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid email or token.",
        )

    if token_has_expired(cast(datetime, token_record.expires_at)):
        await db.delete(token_record)
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid email or token.",
        )

    user_email = str(user.email)
    try:
        user.password = data.password
        await db.delete(token_record)
        await db.commit()
    except SQLAlchemyError as error:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while resetting the password.",
        ) from error

    background_tasks.add_task(
        email_sender.send_password_reset_complete_email,
        user_email,
        build_account_link("login/"),
    )
    return MessageResponseSchema(message="Password reset successfully.")


@router.post(
    "/login/",
    response_model=UserLoginResponseSchema,
    summary="User Login",
    status_code=status.HTTP_201_CREATED,
)
async def login_user(
        login_data: UserLoginRequestSchema,
        db: AsyncSession = Depends(get_db),
        settings: BaseAppSettings = Depends(get_settings),
        jwt_manager: JWTAuthManagerInterface = Depends(get_jwt_auth_manager),
) -> UserLoginResponseSchema:
    stmt = select(UserModel).filter_by(email=login_data.email)
    result = await db.execute(stmt)
    user = result.scalars().first()

    if not user or not user.verify_password(login_data.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is not activated.",
        )

    user_id = user.id
    jwt_refresh_token = jwt_manager.create_refresh_token({"user_id": user_id})
    try:
        refresh_token = RefreshTokenModel.create(
            user_id=user_id,
            days_valid=settings.LOGIN_TIME_DAYS,
            token=jwt_refresh_token,
        )
        db.add(refresh_token)
        await db.flush()
        await db.commit()
    except SQLAlchemyError as error:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while processing the request.",
        ) from error

    jwt_access_token = jwt_manager.create_access_token({"user_id": user_id})
    return UserLoginResponseSchema(
        access_token=jwt_access_token,
        refresh_token=jwt_refresh_token,
    )


@router.post(
    "/refresh/",
    response_model=TokenRefreshResponseSchema,
    summary="Refresh Access Token",
    status_code=status.HTTP_200_OK,
)
async def refresh_access_token(
        token_data: TokenRefreshRequestSchema,
        db: AsyncSession = Depends(get_db),
        jwt_manager: JWTAuthManagerInterface = Depends(get_jwt_auth_manager),
) -> TokenRefreshResponseSchema:
    try:
        decoded_token = jwt_manager.decode_refresh_token(token_data.refresh_token)
        user_id = decoded_token.get("user_id")
    except BaseSecurityError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        ) from error

    stmt = select(RefreshTokenModel).filter_by(token=token_data.refresh_token)
    result = await db.execute(stmt)
    if not result.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token not found.",
        )

    stmt = select(UserModel).filter_by(id=user_id)
    result = await db.execute(stmt)
    if not result.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )

    new_access_token = jwt_manager.create_access_token({"user_id": user_id})
    return TokenRefreshResponseSchema(access_token=new_access_token)
