"""S1 adapter boundary: failures are typed so routing can fall back safely."""

from __future__ import annotations


class SystemOneFailure(Exception):
    """Base class for S1 failures that must not be treated as a decision."""


class SystemOneTimeout(SystemOneFailure):
    """The local classifier exceeded its budget."""


class SystemOneUnavailable(SystemOneFailure):
    """The local classifier is not loaded or cannot run."""
