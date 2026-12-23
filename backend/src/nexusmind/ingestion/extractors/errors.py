"""Shared error for every extractor."""

from nexusmind.core.errors import BadRequestError


class ExtractionError(BadRequestError):
    """Text could not be extracted. The message is safe to show to the user.

    In the worker it becomes `source.processingError` and the source is FAILED.
    """

    default_message = "Could not extract content from this source"
