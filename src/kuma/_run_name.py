"""Caller-declared capture grouping metadata, not Agent or span identity."""

from .errors import ValidationError
from .repository.privacy import scan_sensitive_json


def validate_run_name(value: object) -> str:
    """Accept a new exact 1..200-character safe label, never trim or infer one.

    Used only for new capture metadata, persisted capture reads and exact list
    filters. The older explicit upload contract is deliberately unchanged.
    Names may reach safe summaries, so raw-content consent does not exempt this
    metadata from existing credential checks. Invalid input raises a fixed error
    before collection, persistence or HTTP; caller values never appear in it.
    """
    valid = type(value) is str and 1 <= len(value) <= 200 and value == value.strip()
    if valid:
        try:
            value.encode("utf-8")
        except UnicodeError:
            valid = False
    if not valid or scan_sensitive_json({"run_name": value}, location="run_name"):
        raise ValidationError(
            "run_name must be safe UTF-8 text of 1..200 characters without surrounding whitespace"
        )
    return value
