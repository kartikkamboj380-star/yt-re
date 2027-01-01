"""Exception hierarchy for Kartik Studio.

Every error type here is *actionable*: it either tells the operator what to
supply (``BlockedError``), what went wrong with a media file (``MediaError``),
or which safety rule rejected an operation (``PolicyViolation``).
"""

from __future__ import annotations


class KartikError(Exception):
    """Base class for all Kartik Studio errors."""


class BlockedError(KartikError):
    """The requested capability cannot run in this environment.

    Raised *instead of* silently producing a worse result, so that we never
    claim a feature worked when it did not.
    """


class ToolMissingError(BlockedError):
    """A required external binary (ffmpeg) could not be found."""


class MediaError(KartikError):
    """Input media is missing, corrupt, unsupported, or unreadable."""


class ProtectedMediaError(MediaError):
    """Input is encrypted / DRM-protected. Kartik Studio will not touch it."""


class StorageError(KartikError):
    """Not enough free space, or the destination is not writable."""


class PolicyViolation(KartikError):
    """A request was refused by the built-in safety policy."""


class OwnershipNotAttested(PolicyViolation):
    """The caller has not confirmed they own or may edit the media."""


class CancellationRequested(KartikError):
    """The user cancelled a long-running job.

    Control-flow only: temporary files are cleaned up and the original media
    is left untouched.
    """


def describe(exc: BaseException) -> str:
    """One-line, user-facing rendering of an exception."""
    name = type(exc).__name__
    text = str(exc).strip()
    return f"{name}: {text}" if text else name
