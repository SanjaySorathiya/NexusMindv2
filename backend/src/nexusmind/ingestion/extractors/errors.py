"""Shared error for every extractor."""

from nexusmind.core.errors import BadRequestError


class ExtractionError(BadRequestError):
    """Text could not be extracted. The message is safe to show to the user.

    In the worker it becomes `source.processingError` and the source is FAILED.
    """

    default_message = "Could not extract content from this source"


class TemporaryExtractionError(ExtractionError):
    """Trying again can help (network, rate limit, blocked request). The worker retries it.

    A plain `ExtractionError` is permanent: the worker marks the source FAILED at once.
    """
