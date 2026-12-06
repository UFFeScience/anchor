import json
import tempfile
import unittest
from types import SimpleNamespace

from beeai_framework.tools.handoff import HandoffSchema

from examples.beeai.aq_health_etl.handoff import HandoffToolOutput, IsolatedHandoffTool


class _PrematureAgent:
    """Agent stub that returns normally without producing any artifacts."""

    async def run(self, task):
        return SimpleNamespace(last_message=SimpleNamespace(text="DONE"))


class AQHealthHandoffValidationTests(unittest.IsolatedAsyncioTestCase):
    def _tool(self, role, state):
        return IsolatedHandoffTool(
            _PrematureAgent(),
            name=role,
            description="test handoff",
            state=state,
        )

    async def test_incomplete_handoff_allows_one_retry_then_fails(self):
        state = {"run_id": "test", "runs_root": tempfile.mkdtemp(), "artifacts": {}}
        tool = self._tool("ingestion_agent", state)

        first = await tool._run(HandoffSchema(task="run"), None, None)
        second = await tool._run(HandoffSchema(task="recover"), None, None)

        self.assertIsInstance(first, HandoffToolOutput)
        self.assertEqual(json.loads(first.result)["status"], "incomplete")
        self.assertTrue(json.loads(first.result)["retryable"])
        self.assertEqual(json.loads(first.result)["missing_activities"], ["ingestion_agent"])
        self.assertEqual(json.loads(second.result)["status"], "failed")
        self.assertFalse(json.loads(second.result)["retryable"])

    async def test_retry_budget_is_independent_per_specialist(self):
        state = {"run_id": "test", "runs_root": tempfile.mkdtemp(), "artifacts": {}}
        ingestion = self._tool("ingestion_agent", state)
        integration = self._tool("integration_agent", state)

        ingestion_result = await ingestion._run(HandoffSchema(task="run"), None, None)
        integration_result = await integration._run(HandoffSchema(task="run"), None, None)

        self.assertTrue(json.loads(ingestion_result.result)["retryable"])
        self.assertTrue(json.loads(integration_result.result)["retryable"])
        self.assertEqual(state["handoff_retries"], {"ingestion_agent": 1, "integration_agent": 1})


if __name__ == "__main__":
    unittest.main()
