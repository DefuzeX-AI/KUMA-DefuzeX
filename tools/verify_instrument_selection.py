"""Selection wrapper preserves existing hook ownership and failure boundaries."""

import importlib
import os
import unittest
from unittest.mock import patch

from kuma import capture_instrumentation as wiring
from kuma.errors import ConfigurationError, ValidationError

api = importlib.import_module("kuma.instrument")


class InstrumentSelectionTests(unittest.TestCase):
    def test_selection_atomic_failure_clear_and_explicit_scope(self):
        provider = object()
        info = {"framework": "openai", "status": "kuma_enabled"}
        with (
            patch.object(wiring, "_SELECTION", None),
            patch.object(
                wiring, "prepare_instrumentation", return_value=(provider, info)
            ) as prepare,
        ):
            self.assertEqual(api.instrument("openai", tracer_provider=provider), info)
            self.assertEqual(wiring._SELECTION, ("openai", provider, None))
            wiring.capture_instrumentation(None, None)
            prepare.assert_called_with("openai", provider, None)
            wiring.capture_instrumentation("existing", None, None)
            prepare.assert_called_with("existing", None, None)
            explicit = object()
            wiring.capture_instrumentation("existing", explicit, None)
            prepare.assert_called_with("existing", explicit, None)
            wiring.capture_instrumentation(None, explicit)
            prepare.assert_called_with("existing", explicit, None)
            prepare.side_effect = ConfigurationError("Synthetic failure")
            with self.assertRaises(ConfigurationError):
                api.instrument("langchain")
            self.assertEqual(wiring._SELECTION, ("openai", provider, None))
            count = prepare.call_count
            self.assertEqual(
                api.instrument(False), {"framework": "none", "status": "cleared"}
            )
            self.assertIsNone(wiring._SELECTION)
            self.assertEqual(prepare.call_count, count)

    def test_environment_and_invalid_inputs(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(api, "select_instrumentation") as select,
        ):
            with self.assertRaises(ValidationError):
                api.instrument()
            with self.assertRaises(ConfigurationError):
                api.instrument(True)
            for value in (1, [], "existing", "future"):
                with self.assertRaises((ValidationError, ConfigurationError)):
                    api.instrument(value)
            select.assert_not_called()
            os.environ["KUMA_INSTRUMENT"] = "1"
            os.environ["KUMA_CAPTURE_FRAMEWORK"] = "langgraph"
            api.instrument()
            select.assert_called_once_with("langgraph", None, None)
