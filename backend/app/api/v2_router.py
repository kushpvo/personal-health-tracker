"""Compose the staged v2 APIs for callers with a v2 authentication dependency."""

from pathlib import Path

from fastapi import APIRouter, Depends

from app.api.v2_ingest import create_v2_ingest_router
from app.api.v2_mutations import MutationActor, create_mutation_router
from app.api.v2_reads import create_v2_reads_router


def create_v2_router(
    *, engine, storage_root: Path, authenticate, parser_version: str,
    max_bytes: int, max_pages: int, max_pixels_per_page: int,
) -> APIRouter:
    """Build routers without registering them against the legacy application's database."""
    def effective_owner(actor: MutationActor = Depends(authenticate)) -> int:
        return actor.owner_id

    router = APIRouter()
    router.include_router(create_v2_ingest_router(
        engine=engine, storage_root=storage_root, effective_owner=effective_owner, parser_version=parser_version,
        max_bytes=max_bytes, max_pages=max_pages, max_pixels_per_page=max_pixels_per_page,
    ))
    router.include_router(create_mutation_router(engine, authenticate))
    router.include_router(create_v2_reads_router(engine=engine, storage_root=storage_root,
                                                 effective_owner=effective_owner))
    return router
