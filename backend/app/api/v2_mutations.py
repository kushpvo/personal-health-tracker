"""Staged report draft mutations with explicitly injected identity and database."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.services.v2_publication import PublicationError, confirm_revision
from app.services.v2_review import ReviewError, begin_draft, reject_draft, save_draft


@dataclass(frozen=True)
class MutationActor:
    """Actual authenticated actor and effective owner resolved by the server."""

    actor_id: int
    owner_id: int


class RevisionReceipt(BaseModel):
    """Staged response carrying the resulting revision ID."""

    revision_id: int


class _ErrorField(BaseModel):
    path: str
    code: str


class _ErrorDetails(BaseModel):
    code: str
    message: str
    fields: list[_ErrorField]


class _MutationError(BaseModel):
    error: _ErrorDetails


_MAX_ID = 2**63 - 1
_Id = Annotated[int, Field(strict=True, ge=1, le=_MAX_ID)]
_ReportId = Annotated[int, Path(ge=1, le=_MAX_ID)]
_KeyHeader = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


class _RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Annotated[StrictStr, Field(min_length=1)]


class _BeginRequest(_RevisionRequest):
    expected_active_revision_id: _Id


class _RejectRequest(_RevisionRequest):
    expected_draft_id: _Id


class _ConfirmRequest(_RejectRequest):
    expected_active_revision_id: _Id | None


_CONFLICTS = {
    "stale_draft": "The draft has changed.",
    "stale_revision": "The report revision has changed.",
    "draft_exists": "A draft already exists for this report.",
    "extraction_in_progress": "Extraction is in progress for this report.",
    "idempotency_key_reused": "The idempotency key is already bound to another request.",
}
_VALIDATION_ERRORS = {
    "duplicate_position", "invalid_bounds", "invalid_confirmation", "invalid_date",
    "invalid_date_evidence", "invalid_decimal", "invalid_exclusion_reason", "invalid_fields",
    "invalid_id", "invalid_idempotency_key", "invalid_interval_state", "invalid_observation_membership",
    "invalid_reference", "invalid_result", "invalid_reviewed_value", "invalid_text", "invalid_value",
    "no_included_observations", "unparsed_reviewed_value", "unreviewed_reported_interval",
}
_SAFE_REQUEST_FIELDS = {"reason", "expected_draft_id", "expected_active_revision_id"}


def _error(status: int, code: str, message: str, fields: list[dict] | None = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={
        "error": {"code": code, "message": message, "fields": fields or []},
    })


def _request_field(location: tuple) -> str:
    if location == ("path", "report_id"):
        return "report_id"
    if location == ("header", "Idempotency-Key"):
        return "Idempotency-Key"
    if len(location) == 2 and location[0] == "body" and location[1] in _SAFE_REQUEST_FIELDS:
        return location[1]
    return "body"


def _service_error(exc: ReviewError | PublicationError) -> JSONResponse:
    if exc.code == "document_not_found":
        return _error(404, exc.code, "The report is unavailable.")
    if exc.code in _CONFLICTS:
        return _error(409, exc.code, _CONFLICTS[exc.code])
    if exc.code in _VALIDATION_ERRORS:
        path = exc.path if isinstance(exc, ReviewError) else None
        fields = [{"path": path, "code": exc.code}] if path else []
        return _error(422, exc.code, "The draft request could not be applied.", fields)
    return _error(500, "mutation_failed", "The draft mutation failed.")


class _MutationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def respond(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                fields = sorted({_request_field(tuple(item["loc"])) for item in exc.errors()})
                code = "invalid_idempotency_key" if fields == ["Idempotency-Key"] else "invalid_request"
                return _error(422, code, "The draft request has invalid fields.", [
                    {"path": path, "code": "invalid_value"} for path in fields
                ])
            except (ReviewError, PublicationError) as exc:
                return _service_error(exc)
            except SQLAlchemyError:
                return _error(500, "mutation_failed", "The draft mutation failed.")

        return respond


def _idempotency_key(request: Request, key: _KeyHeader) -> str:
    if not key.strip() or len(request.headers.getlist("Idempotency-Key")) != 1:
        raise ReviewError("invalid_idempotency_key", "Idempotency-Key")
    return key


def create_mutation_router(engine: Engine, authenticate: Callable[..., MutationActor]) -> APIRouter:
    """Create staged v2 report routes for an explicitly selected app and database."""
    router = APIRouter(
        prefix="/api/v2", route_class=_MutationRoute, tags=["Staged v2 report mutations"],
        responses={status: {"model": _MutationError} for status in (404, 409, 422, 500)},
    )

    @router.put("/reports/{report_id}/draft")
    def save(
        report_id: _ReportId, body: dict[str, Any], actor: Annotated[MutationActor, Depends(authenticate)],
        key: Annotated[str, Depends(_idempotency_key)],
    ) -> RevisionReceipt:
        revision_id = save_draft(
            engine, owner_id=actor.owner_id, actor_id=actor.actor_id, document_id=report_id,
            payload=body, key=key,
        )
        return RevisionReceipt(revision_id=revision_id)

    @router.post("/reports/{report_id}/draft", status_code=201)
    def begin(
        report_id: _ReportId, body: _BeginRequest, actor: Annotated[MutationActor, Depends(authenticate)],
        key: Annotated[str, Depends(_idempotency_key)],
    ) -> RevisionReceipt:
        revision_id = begin_draft(
            engine, owner_id=actor.owner_id, actor_id=actor.actor_id, document_id=report_id,
            expected_active_revision_id=body.expected_active_revision_id, reason=body.reason, key=key,
        )
        return RevisionReceipt(revision_id=revision_id)

    @router.post("/reports/{report_id}/draft/reject")
    def reject(
        report_id: _ReportId, body: _RejectRequest, actor: Annotated[MutationActor, Depends(authenticate)],
        key: Annotated[str, Depends(_idempotency_key)],
    ) -> RevisionReceipt:
        revision_id = reject_draft(
            engine, owner_id=actor.owner_id, actor_id=actor.actor_id, document_id=report_id,
            expected_draft_id=body.expected_draft_id, reason=body.reason, key=key,
        )
        return RevisionReceipt(revision_id=revision_id)

    @router.post("/reports/{report_id}/draft/confirm")
    def confirm(
        report_id: _ReportId, body: _ConfirmRequest, actor: Annotated[MutationActor, Depends(authenticate)],
        key: Annotated[str, Depends(_idempotency_key)],
    ) -> RevisionReceipt:
        revision_id = confirm_revision(
            engine, owner_id=actor.owner_id, actor_id=actor.actor_id, document_id=report_id,
            expected_draft_id=body.expected_draft_id, expected_active_revision_id=body.expected_active_revision_id,
            reason=body.reason, key=key,
        )
        return RevisionReceipt(revision_id=revision_id)

    return router
