from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from database import get_db
from models import UserRow
from security import decode_token


oauth2 = OAuth2PasswordBearer(tokenUrl="/auth/login")


def current_user(token: str = Depends(oauth2),
                 db: Session = Depends(get_db)) -> UserRow:
    username = decode_token(token)
    user = None
    if username:
        user = db.scalar(select(UserRow).where(UserRow.username == username))
    if user is None:
        raise HTTPException(401, "invalid token",
                            headers={"WWW-Authenticate": "Bearer"})
    return user
