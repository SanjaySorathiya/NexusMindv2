"""Source routes. Every route needs a signed-in user. Paths match the old Express server.

Website and YouTube imports only save a PENDING source here. The worker fetches the
text (the old server did it inside the request and could time out). PDF text is still
extracted here, so a scanned PDF is refused with 400 before it reaches Cloudinary.
"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import ValidationError
from starlette.datastructures import UploadFile

from nexusmind.api.deps import DbSession
from nexusmind.auth.deps import CurrentUser, OwnedWorkspace, require_auth
from nexusmind.core.config import Settings
from nexusmind.core.errors import BadRequestError
from nexusmind.core.quota import ensure_quota
from nexusmind.core.schemas import field_errors_of
from nexusmind.db.models import Source, SourceType
from nexusmind.ingestion.extractors import extract_pdf
from nexusmind.sources import service, storage
from nexusmind.sources.schemas import (
    BulkDelete,
    ListQuery,
    SourceOut,
    TextSourceCreate,
    WebsiteImport,
    YoutubeImport,
    youtube_video_id,
)

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/sources", tags=["sources"], dependencies=require_auth
)

MAX_PDF_BYTES = 4 * 1024 * 1024  # same as the old server (Vercel body limit)
_MULTIPART_OVERHEAD = 64 * 1024
MAX_TITLE = 200


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def _queue(request: Request, db: DbSession, source: Source) -> SourceOut:
    producer = request.app.state.resources.kafka_producer
    return SourceOut.model_validate(await service.queue_processing(db, producer, source))


@router.get("", response_model=list[SourceOut])
async def list_sources(
    workspace: OwnedWorkspace,
    db: DbSession,
    q: Annotated[str | None, Query()] = None,
    type: Annotated[str | None, Query()] = None,
    status_: Annotated[str | None, Query(alias="status")] = None,
) -> list[SourceOut]:
    try:
        query = ListQuery.model_validate({"q": q, "type": type, "status": status_})
    except ValidationError as exc:
        raise BadRequestError("Invalid query parameters", details=field_errors_of(exc)) from exc
    rows = await service.list_sources(db, workspace.id, query)
    return [SourceOut.model_validate(row) for row in rows]


@router.get("/{source_id}", response_model=SourceOut)
async def get_source(source_id: str, workspace: OwnedWorkspace, db: DbSession) -> SourceOut:
    return SourceOut.model_validate(await service.get_source(db, workspace.id, source_id))


@router.post("/text-markdown", status_code=status.HTTP_201_CREATED, response_model=SourceOut)
async def create_text_source(
    body: TextSourceCreate,
    request: Request,
    user: CurrentUser,
    workspace: OwnedWorkspace,
    db: DbSession,
) -> SourceOut:
    ensure_quota(user, _settings(request).token_quota_per_user)
    source = await service.create_source(
        db,
        workspace_id=workspace.id,
        type=SourceType(body.type),
        title=body.title,
        content=body.content,
    )
    return await _queue(request, db, source)


@router.post("/pdf", status_code=status.HTTP_201_CREATED, response_model=SourceOut)
async def upload_pdf(
    request: Request, user: CurrentUser, workspace: OwnedWorkspace, db: DbSession
) -> SourceOut:
    """Multipart form: `file` (PDF, max 4 MB) and optional `title`."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_PDF_BYTES + _MULTIPART_OVERHEAD:
        raise BadRequestError("File too large")  # refuse before reading the body

    # `async with` closes the spooled temp file when done.
    async with request.form(max_files=1, max_fields=5) as form:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise BadRequestError("PDF file is required")
        if upload.content_type != "application/pdf":
            raise BadRequestError("Only PDF files are allowed")
        data = await upload.read(MAX_PDF_BYTES + 1)
        filename = upload.filename or "document.pdf"
        raw_title = form.get("title")

    if len(data) > MAX_PDF_BYTES:
        raise BadRequestError("File too large")
    if not data.startswith(b"%PDF-"):
        raise BadRequestError("Only PDF files are allowed")

    title = raw_title.strip() if isinstance(raw_title, str) else ""
    if len(title) > MAX_TITLE:
        raise BadRequestError(
            "Validation failed",
            details={"title": [f"String should have at most {MAX_TITLE} characters"]},
        )

    settings = _settings(request)
    ensure_quota(user, settings.token_quota_per_user)

    # Extract before the upload, so scanned or broken PDFs never reach Cloudinary.
    pdf = await asyncio.to_thread(extract_pdf, data)
    stored = await storage.upload_pdf(settings, data, filename)

    source = await service.create_source(
        db,
        workspace_id=workspace.id,
        type=SourceType.PDF,
        title=title or _strip_pdf_suffix(filename),
        content=pdf.text,
        metadata={
            "fileUrl": stored.secure_url,
            "fileName": stored.original_filename,
            "fileSize": stored.bytes,
            "publicId": stored.public_id,
            "resourceType": stored.resource_type,
            "pageCount": pdf.page_count,
            "pages": pdf.pages,
        },
    )
    return await _queue(request, db, source)


def _strip_pdf_suffix(filename: str) -> str:
    return filename[:-4] if filename.lower().endswith(".pdf") else filename


@router.post("/website", status_code=status.HTTP_201_CREATED, response_model=SourceOut)
async def import_website(
    body: WebsiteImport,
    request: Request,
    user: CurrentUser,
    workspace: OwnedWorkspace,
    db: DbSession,
) -> SourceOut:
    """Saves a PENDING source. The worker scrapes the page with Firecrawl.

    Without a title, the URL is used until the worker replaces it with the page title.
    """
    settings = _settings(request)
    ensure_quota(user, settings.token_quota_per_user)
    if not settings.firecrawl_api_key.get_secret_value():
        raise BadRequestError("Firecrawl is not configured on the server")

    source = await service.create_source(
        db,
        workspace_id=workspace.id,
        type=SourceType.WEBSITE,
        title=body.title or body.url,
        url=body.url,
        metadata={"importedFrom": body.url, "autoTitle": not body.title},
    )
    return await _queue(request, db, source)


@router.post("/youtube", status_code=status.HTTP_201_CREATED, response_model=SourceOut)
async def import_youtube(
    body: YoutubeImport,
    request: Request,
    user: CurrentUser,
    workspace: OwnedWorkspace,
    db: DbSession,
) -> SourceOut:
    """Saves a PENDING source. The worker fetches the transcript."""
    video_id = youtube_video_id(body.url)
    if video_id is None:
        raise BadRequestError("Enter a valid YouTube URL")
    ensure_quota(user, _settings(request).token_quota_per_user)

    source = await service.create_source(
        db,
        workspace_id=workspace.id,
        type=SourceType.YOUTUBE,
        title=body.title or f"YouTube: {video_id}",
        url=body.url,
        metadata={"videoId": video_id},
    )
    return await _queue(request, db, source)


@router.post("/bulk-delete", status_code=status.HTTP_204_NO_CONTENT)
async def bulk_delete(
    body: BulkDelete, request: Request, workspace: OwnedWorkspace, db: DbSession
) -> Response:
    deleted = await service.bulk_delete(db, workspace.id, body.source_ids)
    await _cleanup(request, workspace.id, deleted)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{source_id}/retry", response_model=SourceOut)
async def retry_source(
    source_id: str,
    request: Request,
    user: CurrentUser,
    workspace: OwnedWorkspace,
    db: DbSession,
) -> SourceOut:
    """Only FAILED or PENDING sources. Old chunks are removed before the new run."""
    ensure_quota(user, _settings(request).token_quota_per_user)
    source = await service.get_source(db, workspace.id, source_id)
    source = await service.reset_for_retry(db, source)
    return await _queue(request, db, source)


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_source(
    source_id: str, request: Request, workspace: OwnedWorkspace, db: DbSession
) -> Response:
    deleted = await service.delete_source(db, workspace.id, source_id)
    await _cleanup(request, workspace.id, [deleted])
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _cleanup(request: Request, workspace_id: str, sources: list[Source]) -> None:
    """Remove vectors and stored PDF files of deleted sources (best effort)."""
    await service.delete_vectors(
        request.app.state.resources.vectors, workspace_id, [source.id for source in sources]
    )
    settings = _settings(request)
    for source in sources:
        public_id = (source.meta or {}).get("publicId")
        if source.type == SourceType.PDF and isinstance(public_id, str):
            resource_type = str((source.meta or {}).get("resourceType") or "raw")
            await storage.delete_file(settings, public_id, resource_type)
