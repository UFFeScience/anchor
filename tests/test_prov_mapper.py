import unittest

from anchor.prov.mapper import build_prov_document


class ProvMapperTests(unittest.TestCase):
    def test_canonical_rows_export_without_legacy_entity_model(self) -> None:
        document = build_prov_document(
            {
                "participants": [
                    {"participant_id": "agent-1", "type": "agent", "name": "orchestrator", "supervisor_id": None},
                    {"participant_id": "tool-1", "type": "tool", "name": "sequence_validator", "supervisor_id": None},
                ],
                "capabilities": [
                    {
                        "capability_id": "cap-1",
                        "owner_participant_id": "agent-1",
                        "target_participant_id": "tool-1",
                        "type": "tool_access",
                        "constraints_json": None,
                        "evidence_json": None,
                    }
                ],
                "workflow_executions": [
                    {
                        "workflow_exec_id": "run-1",
                        "workflow_id": "workflow-1",
                        "status": "finished",
                        "started_at": "2026-01-01T00:00:00+00:00",
                        "ended_at": "2026-01-01T00:00:01+00:00",
                        "goal": "Validate FASTA",
                        "final_output_json": None,
                        "runtime_environment_json": None,
                        "telemetry_json": None,
                    }
                ],
                "intentions": [],
                "task_executions": [],
                "interactions": [],
                "relations": [],
            }
        )

        self.assertGreaterEqual(len(document.get_records()), 4)
        self.assertIn(
            "participant",
            {namespace.prefix for namespace in document.get_registered_namespaces()},
        )


if __name__ == "__main__":
    unittest.main()
