import unittest

from anchor.adapters.beeai import (
    AnchorToolProcessor,
    TASK_EXECUTION_ID_ATTRIBUTE,
    install_beeai_adapter,
    is_handoff_tool,
)


class _NormalTool:
    input_schema = type("NormalSchema", (), {})


class _CustomHandoffTool:
    input_schema = type("HandoffSchema", (), {})


class BeeAIAdapterTests(unittest.TestCase):
    def test_handoff_detection_uses_schema_not_only_class_name(self):
        self.assertFalse(is_handoff_tool(_NormalTool()))
        self.assertTrue(is_handoff_tool(_CustomHandoffTool()))

    def test_install_replaces_only_the_tool_processor_entry(self):
        from beeai_framework.tools.tool import Tool
        from openinference.instrumentation.beeai.processors.locator import ProcessorLocator

        install_beeai_adapter()

        self.assertIs(ProcessorLocator.entries[Tool], AnchorToolProcessor)
        self.assertEqual(TASK_EXECUTION_ID_ATTRIBUTE, "anchor.task_exec_id")


if __name__ == "__main__":
    unittest.main()
