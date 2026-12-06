"""Shared validation for caller-supplied trajectory run metadata."""

from .errors import ValidationError


def validate_run_name(value: object) -> str:
    """Validate a present name without trimming or normalizing it."""
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or value != value.strip()
    ):
        raise ValidationError(
            "run_name must be 1..128 characters without surrounding whitespace"
        )
    return value
