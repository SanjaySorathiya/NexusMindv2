"""PDF file storage on Cloudinary (raw files, signed server-side uploads)."""

import asyncio
import io
import logging
from dataclasses import dataclass
from typing import Any

import cloudinary.uploader
from cloudinary.exceptions import Error as CloudinaryError

from nexusmind.core.config import Settings
from nexusmind.core.errors import BadRequestError

logger = logging.getLogger("nexusmind.sources.storage")


@dataclass(frozen=True)
class StoredFile:
    secure_url: str
    public_id: str
    bytes: int
    original_filename: str
    resource_type: str


def _credentials(settings: Settings) -> dict[str, str]:
    """Per-call credentials, so no global Cloudinary config is needed."""
    api_key = settings.cloudinary_api_key.get_secret_value()
    api_secret = settings.cloudinary_api_secret.get_secret_value()
    if not (settings.cloudinary_cloud_name and api_key and api_secret):
        raise BadRequestError("Cloudinary is not configured on the server")
    return {
        "cloud_name": settings.cloudinary_cloud_name,
        "api_key": api_key,
        "api_secret": api_secret,
    }


async def upload_pdf(settings: Settings, data: bytes, filename: str) -> StoredFile:
    """Upload the PDF. Raises 400 with Cloudinary's message when the upload is refused."""
    credentials = _credentials(settings)
    buffer = io.BytesIO(data)
    buffer.name = filename  # the SDK needs a name for in-memory files

    def _upload() -> dict[str, Any]:
        result: dict[str, Any] = cloudinary.uploader.upload(
            buffer,
            folder=settings.cloudinary_folder,
            resource_type="raw",
            filename_override=filename,
            **credentials,
        )
        return result

    try:
        result = await asyncio.to_thread(_upload)
    except CloudinaryError as exc:
        logger.warning("Cloudinary upload failed: %s", exc)
        raise BadRequestError(str(exc) or "Cloudinary upload failed") from exc

    return StoredFile(
        secure_url=result["secure_url"],
        public_id=result["public_id"],
        bytes=int(result["bytes"]),
        original_filename=filename,
        resource_type="image" if result.get("resource_type") == "image" else "raw",
    )


async def delete_file(settings: Settings, public_id: str, resource_type: str = "raw") -> None:
    """Delete a stored file. Best effort: errors are logged, not raised."""
    try:
        credentials = _credentials(settings)
        await asyncio.to_thread(
            cloudinary.uploader.destroy,
            public_id,
            resource_type=resource_type,
            invalidate=True,
            **credentials,
        )
    except Exception:
        logger.exception("Failed to delete Cloudinary file %s", public_id)
