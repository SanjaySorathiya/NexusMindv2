from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["health"])


class RootResponse(BaseModel):
    message: str


class HealthResponse(BaseModel):
    status: Literal["ok"]


@router.get("/")
async def root() -> RootResponse:
    return RootResponse(message="Hello")


@router.get("/health")
async def health() -> HealthResponse:
    return HealthResponse(status="ok")
