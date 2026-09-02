"""Sample FastAPI router that calls into the service layer.

Used as a fixture for get_execution_flow: the router calls get_user_service,
which calls UserRepository.get_by_id.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .sample_service import get_user_service, get_db

router = APIRouter()


@router.get("/users/{user_id}")
def get_user_endpoint(user_id: int, db: Session = Depends(get_db)) -> dict:
    """GET /users/{user_id} -- returns a single user or 404."""
    return get_user_service(user_id, db)
