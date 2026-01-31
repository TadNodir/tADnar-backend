from fastapi import APIRouter, Query

from ..services.resolve import resolve_brand_via_searchapi, ResolvedBusiness

router = APIRouter()


@router.get("/resolve", response_model=ResolvedBusiness)
async def resolve(q: str = Query(..., min_length=2, max_length=200)):
    return await resolve_brand_via_searchapi(q)
