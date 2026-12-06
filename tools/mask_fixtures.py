"""Synthetic user-authored masks, not SDK policy or built-in credential matching."""

from collections.abc import Mapping

from kuma.mask import MaskSpansResult, SpanPatch


def content_mask(*, literal=None, field=None):
    def transform(value):
        if isinstance(value, Mapping):
            return {
                key: "[REDACTED]" if key == field else transform(child)
                for key, child in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [transform(child) for child in value]
        if type(value) is str and literal:
            return value.replace(literal, "[REDACTED]")
        return value

    def hook(*, params):
        return MaskSpansResult(
            {
                identity: SpanPatch(
                    set_attributes={
                        key: transform(value)
                        for key, value in span.attributes.items()
                        if key in {"input.value", "output.value"}
                    }
                )
                for identity, span in params.spans.items()
            }
        )

    return hook
