"""Bounded conversion for JSON values accepted by public SDK contracts."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Mapping
from dataclasses import fields, is_dataclass
from pathlib import PurePath
from types import MappingProxyType
from typing import Any


def plain_json(value: Any) -> Any:
    """Return a detached JSON-shaped copy: dataclasses and mappings become
    dicts, lists/tuples become lists, paths become POSIX strings.

    Leaf values are not validated; callers that need strict JSON use
    :func:`detach_json`.
    """
    if is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: plain_json(getattr(value, field.name))
            for field in fields(value)
        }
    if isinstance(value, Mapping):
        return {str(key): plain_json(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain_json(child) for child in value]
    if isinstance(value, PurePath):
        return value.as_posix()
    return value


def canonical_text(value: Any, *, ascii: bool) -> str:
    """Serialize finite JSON canonically: sorted keys, no spaces, no NaN.

    ``ascii`` must match what each caller used before: it changes the bytes,
    and therefore every digest and idempotency key derived from them, for
    non-ASCII text. Integer precision is preserved.
    """
    return json.dumps(
        value,
        ensure_ascii=ascii,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def canonical_digest(value: Any, *, ascii: bool) -> str:
    """SHA-256 hex digest of :func:`canonical_text` encoded as UTF-8."""
    return hashlib.sha256(canonical_text(value, ascii=ascii).encode()).hexdigest()


class FrozenMap(Mapping):
    """Immutable, hashable and picklable mapping used for frozen public values.

    ``types.MappingProxyType`` is read-only but cannot be hashed, pickled or
    deep-copied, so frozen dataclasses holding one (``TestReport``, ``Case``,
    ``KumaError.details``...) failed ``hash()``, ``copy.deepcopy``, ``pickle``
    and ``ProcessPoolExecutor`` transfer. This type keeps the read-only mapping
    API (including ``copy()`` and ``|`` returning a plain dict) and equality
    with any mapping holding the same items.
    """

    __slots__ = ("_data", "_hash")

    def __init__(self, data: Any = ()) -> None:
        if hasattr(self, "_data"):
            raise AttributeError("FrozenMap is immutable")
        frozen = {key: _freeze_member(value) for key, value in dict(data).items()}
        object.__setattr__(self, "_data", MappingProxyType(frozen))
        object.__setattr__(self, "_hash", None)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("FrozenMap is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("FrozenMap is immutable")

    def __getitem__(self, key: Any) -> Any:
        return self._data[key]

    def __iter__(self) -> Any:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, key: Any) -> bool:
        return key in self._data

    def __hash__(self) -> int:
        if self._hash is None:
            object.__setattr__(self, "_hash", hash(frozenset(self._data.items())))
        return self._hash

    def __repr__(self) -> str:
        return f"FrozenMap({self.copy()!r})"

    def __reduce__(self) -> tuple[Any, ...]:
        return (FrozenMap, (self.copy(),))

    def __copy__(self) -> FrozenMap:
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> FrozenMap:
        import copy

        return FrozenMap(copy.deepcopy(self.copy(), memo))

    def copy(self) -> dict[Any, Any]:
        """Return a shallow plain-dict copy, like ``MappingProxyType.copy()``."""
        return dict(self._data)

    def __or__(self, other: Any) -> Any:
        if not isinstance(other, Mapping):
            return NotImplemented
        return {**self._data, **other}

    def __ror__(self, other: Any) -> Any:
        if not isinstance(other, Mapping):
            return NotImplemented
        return {**other, **self._data}


def _freeze_member(value: Any) -> Any:
    """Detach nested containers while preserving already frozen contract objects."""
    if isinstance(value, FrozenMap):
        return value
    if isinstance(value, Mapping):
        return FrozenMap(value)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_member(child) for child in value)
    if isinstance(value, set):
        return frozenset(_freeze_member(child) for child in value)
    return value


MAX_JSON_CONTAINER_DEPTH = 256


class JsonStructureError(ValueError):
    """Report an invalid JSON graph without retaining or displaying its values."""


def is_finite_number(value: Any) -> bool:
    """Accept real numeric scalars representable as finite floats, excluding bool.

    Recovery timestamps and configuration durations use floating-point clocks.
    Unlike arbitrary JSON integers, their values must not overflow conversion.
    Unsupported types and overflowing integers return False without I/O or an
    exception containing the caller's value.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _transform_json(
    value: Any,
    *,
    freeze: bool,
    depth: int,
    active_containers: set[int],
    object_fields: Callable[[Any], Mapping[str, Any] | None] | None = None,
) -> Any:
    """Copy one JSON graph while enforcing finite scalars, depth, and acyclicity.

    Args:
        value: Candidate scalar or container. Mappings and ``list``/``tuple``
            containers are supported; other Sequence implementations retain
            their existing unsupported-object behavior.
        freeze: Return read-only mappings and tuples when ``True``; otherwise
            return ordinary detached dictionaries and lists.
        depth: Number of containers on the current ancestor path. The root
            container therefore enters at depth one.
        active_containers: Object identities on the current traversal path.
            Identities are removed when their container finishes, so a shared
            child used by two siblings is not mistaken for a cycle.
        object_fields: Optional boundary-owned projection for supported typed
            objects. A returned mapping is traversed as the object's JSON
            representation without consuming a user JSON container-depth
            level; ``None`` leaves unsupported objects rejected.

    Returns:
        A detached value containing only finite JSON scalar types and built-in
        containers, optionally frozen.

    Raises:
        JsonStructureError: If a value is unsupported, non-finite, cyclic, or
            deeper than :data:`MAX_JSON_CONTAINER_DEPTH`.
        Exception: A custom Mapping may raise while exposing its items. Public
            SDK boundaries catch and replace such failures with stable errors.

    Preconditions:
        ``active_containers`` belongs only to this traversal. Callers must not
        reuse it across independent values.

    Postconditions:
        Success shares no mutable container with ``value``. Failure retains no
        caller value or object representation in the raised message.

    Side Effects:
        Iterates custom Mapping objects and calls ``str`` on their keys, matching
        the SDK's established mapping-to-JSON behavior. It performs no I/O.

    Security/Privacy:
        Error text contains only a stable structural reason, never a key,
        scalar value, object representation, or host detail.
    """
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        raise JsonStructureError("non-finite JSON number")
    projected_fields = object_fields(value) if object_fields is not None else None
    projected_object = projected_fields is not None and not isinstance(value, Mapping)
    mapping_value = value if isinstance(value, Mapping) else projected_fields
    if mapping_value is None and not isinstance(value, (list, tuple)):
        raise JsonStructureError("unsupported JSON value")
    if not projected_object and depth >= MAX_JSON_CONTAINER_DEPTH:
        raise JsonStructureError("JSON container depth exceeded")

    identity = id(value)
    if identity in active_containers:
        raise JsonStructureError("cyclic JSON value")
    active_containers.add(identity)
    try:
        if mapping_value is not None:
            child_depth = depth if projected_object else depth + 1
            transformed = {
                str(key): _transform_json(
                    child,
                    freeze=freeze,
                    depth=child_depth,
                    active_containers=active_containers,
                    object_fields=object_fields,
                )
                for key, child in mapping_value.items()
            }
            return FrozenMap(transformed) if freeze else transformed
        transformed_items = tuple(
            _transform_json(
                child,
                freeze=freeze,
                depth=depth + 1,
                active_containers=active_containers,
                object_fields=object_fields,
            )
            for child in value
        )
        return transformed_items if freeze else list(transformed_items)
    finally:
        active_containers.remove(identity)


def detach_json(
    value: Any,
    *,
    object_fields: Callable[[Any], Mapping[str, Any] | None] | None = None,
) -> Any:
    """Return a mutable JSON copy after bounded graph and encoder validation.

    Args:
        value: Candidate public payload. Mappings and ``list``/``tuple`` values
            may contain at most 256 nested containers, counting a container at
            the root as level one.
        object_fields: Optional internal projection used by an owning public
            boundary to expose explicitly supported typed objects as mappings.
            Ordinary payload validation leaves this unset and therefore still
            rejects arbitrary objects. Projected contract wrappers do not
            consume the 256-level budget enforced on their JSON fields.

    Returns:
        A detached graph made only of dictionaries, lists, and finite JSON
        scalars. Reused but acyclic child containers are copied independently.

    Raises:
        JsonStructureError: If the graph is cyclic, too deep, non-finite,
            unsupported, or rejected by Python's JSON encoder.
        Exception: A custom Mapping may fail while being inspected. SDK caller
            boundaries convert this to their stable public error type.

    Postconditions:
        Successful output can be serialized with ``allow_nan=False`` and cannot
        be mutated through a caller-owned container.

    Side Effects:
        Iterates custom Mapping values once; performs no persistence, Evidence,
        network, model, or billing operation.

    Security/Privacy:
        Structural failure messages never include caller data.
    """
    try:
        plain = _transform_json(
            value,
            freeze=False,
            depth=0,
            active_containers=set(),
            object_fields=object_fields,
        )
        json.dumps(plain, allow_nan=False)
    except JsonStructureError:
        raise
    except (RecursionError, TypeError, ValueError) as exc:
        raise JsonStructureError("invalid JSON value") from exc
    return plain


def freeze_json(value: Any) -> Any:
    """Return a recursively immutable copy of one bounded JSON value.

    Args:
        value: Candidate public contract field following the same accepted
            shapes and 256-container depth limit as :func:`detach_json`.

    Returns:
        Finite scalars unchanged, mappings as ``FrozenMap``, and arrays
        as tuples. Shared aliases remain valid but become detached copies.

    Raises:
        JsonStructureError: If ``value`` is cyclic, too deep, non-finite, or not
            JSON compatible.
        Exception: A custom Mapping may fail while being inspected. Contract
            constructors replace this with a stable SDK validation error.

    Postconditions:
        Success cannot be changed through the source containers and is safe for
        immutable Input, Submission, Evidence, and report contracts.

    Side Effects:
        Iterates a custom Mapping once during detachment. No external I/O or SDK
        lifecycle state is touched.
    """
    plain = detach_json(value)
    return _transform_json(
        plain,
        freeze=True,
        depth=0,
        active_containers=set(),
    )


__all__ = [
    "MAX_JSON_CONTAINER_DEPTH",
    "JsonStructureError",
    "detach_json",
    "freeze_json",
]
