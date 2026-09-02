"""Sample FastAPI service module used as a test fixture.

This file exercises the analyzer: imports, a class with methods, decorators,
type annotations, defaults, multiple return statements, a loop that can be
simplified, an external call, and a caller in the same file.
"""

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session


class UserRepository:
    """Database access for users."""

    def get_by_id(self, db: Session, user_id: int) -> dict | None:
        """Fetch a single user by id, or return None if not found."""
        user = db.query(User).filter(User.id == user_id).first()
        if user is None:
            return None
        return {"id": user.id, "name": user.name}

    def list_active(self, db: Session, limit: int = 100) -> list[dict]:
        """Return all active users, up to *limit*."""
        users = db.query(User).filter(User.active == True).limit(limit).all()
        result = []
        for u in users:
            result.append({"id": u.id, "name": u.name})
        return result


def get_user_service(user_id: int, db: Session = Depends(get_db)) -> dict:
    """Fetch a user and raise 404 if missing."""
    repo = UserRepository()
    user = repo.get_by_id(db, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


def summarize_names(names: list[str]) -> str:
    """Build a single string from a list of names."""
    summary = ""
    for name in names:
        summary += name + ", "
    return summary


def get_db() -> Session:
    """Yield a database session (dependency placeholder)."""
    return Session()
