"""戏曲/影视片库检索（教学模拟数据）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from companion.api.deps import get_media, get_runtime_context, require_scope
from companion.infra.adapters.base import MediaAdapter
from companion.schemas.common import ApiResponse
from companion.schemas.media import MediaItemResponse
from companion.security.auth import TokenPayload
from companion.security.guards import RuntimeContext
from companion.security.rbac import Action

router = APIRouter(prefix="/media", tags=["media"])


@router.get("/search", response_model=ApiResponse[list[MediaItemResponse]])
async def search_media(
    media_type: str = Query(pattern="^(opera|movie)$"),
    genre: str | None = None,
    era: str | None = None,
    limit: int = Query(default=5, ge=1, le=20),
    ctx: RuntimeContext = Depends(get_runtime_context),
    media: MediaAdapter = Depends(get_media),
    _: TokenPayload = Depends(require_scope(Action.PERSONAL_DIALOGUE)),
) -> ApiResponse[list[MediaItemResponse]]:
    rows = media.search(media_type=media_type, genre=genre, era=era, limit=limit)
    return ApiResponse(data=[MediaItemResponse(**row) for row in rows])
