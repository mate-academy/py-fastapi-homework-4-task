from typing import Annotated

from fastapi import HTTPException, status
from fastapi.params import Depends
from jose import ExpiredSignatureError

from config import get_jwt_auth_manager
from crud.users import get_user_by_id
from database import UserModel, SessionDep
from exceptions import InvalidTokenError, TokenExpiredError
from security.http import TokenDep
from security.token_manager import JWTAuthManager


async def get_authenticated_user(
    db: SessionDep,
    token: TokenDep,
    jwt_manager: Annotated[JWTAuthManager, Depends(get_jwt_auth_manager)],
) -> UserModel:
    invalid_token_exc = HTTPException(status_code=401, detail="Invalid token")

    try:
        data = jwt_manager.decode_access_token(token)
    except TokenExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    except InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format. Expected 'Bearer <token>'",
        )

    user_id = data.get("user_id")

    if not isinstance(user_id, int):
        raise invalid_token_exc

    user = await get_user_by_id(db=db, user_id=user_id)

    if user is None:
        raise HTTPException(status_code=401, detail="User not found or not active.")

    return user


def get_active_user(
    user: Annotated[UserModel, Depends(get_authenticated_user)],
) -> UserModel:
    if not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or not active.")

    return user


ActiveUserDep = Annotated[UserModel, Depends(get_active_user)]
