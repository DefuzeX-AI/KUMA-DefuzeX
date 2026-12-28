"""Python entry points shared by Capture and local integration tooling."""

from ...errors import ConfigurationError
from ..trace_mapping.custom import validation_scope
from .loader import load
from .registrar import Registration


class IntegrationService:
    @staticmethod
    def initialize(findings=None):
        """Build the initial instructions or a focused prompt from SDK findings."""
        from .prompts.builder import build_prompt

        return build_prompt(findings)

    @staticmethod
    def register(directory):
        return Registration(load(directory))

    @staticmethod
    def replay(document, registration):
        """Project a detached saved document. Never install hooks during replay."""
        from ...capture_store import validate_capture

        projected = validate_capture(document)
        if registration.mapping:
            observation = projected["observation"]
            if observation["truncated"]:
                raise ConfigurationError(
                    "Truncated mapping sources require a new capture"
                )
            try:
                registration.mapping.replay(projected)
            except (ValueError, TypeError, RecursionError, OverflowError):
                raise ConfigurationError(
                    "Cannot project recorded mapping sources"
                ) from None
        return validate_capture(projected)

    @classmethod
    def validate(cls, document, *, integration=None):
        """Run both local quality checks. No credential lookup or transport."""
        from ..._trace_check import _analyze

        registration = cls.register(integration) if integration is not None else None
        if registration:
            document = cls.replay(document, registration)
        with validation_scope(registration.mapping if registration else None, document):
            report = _analyze(document)
        if report["findings"]:
            prompt = cls.initialize(report["findings"])
            if prompt:
                report["repair_prompt"] = prompt
        return report
