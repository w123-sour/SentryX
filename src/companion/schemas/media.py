"""戏曲/影视检索。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class MediaSearchRequest(BaseModel):
    media_type: str = Field(pattern="^(opera|movie)$")
    genre: str | None = None
    era: str | None = None
    limit: int = Field(default=5, ge=1, le=20)


class MediaItemResponse(BaseModel):
    media_id: str
    type: str
    title: str
    genre: str | None = None
    era: str | None = None
    artist: str | None = None
    duration: int | None = None
