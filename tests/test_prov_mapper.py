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

    def test_current_model_metadata_is_exported_without_changing_the_mapping(self) -> None:
        document = build_prov_document(
            {
                "participants": [
                    {"participant_id": "agent-1", "type": "agent", "name": "orchestrator", "supervisor_id": None},
                    {"participant_id": "tool-1", "type": "tool", "name": "loader", "supervisor_id": "agent-1"},
                ],
                "capabilities": [
                    {
                        "capability_id": "cap-1",
                        "owner_participant_id": "agent-1",
                        "target_participant_id": "tool-1",
                        "type": "tool_access",
                        "granted_at": "2026-01-01T00:00:00+00:00",
                        "valid_from": None,
                        "valid_until": None,
                        "constraints_json": None,
                        "evidence_json": {"source": "prompt"},
                    }
                ],
                "workflow_executions": [
                    {
                        "workflow_exec_id": "run-1",
                        "workflow_id": "workflow-1",
                        "root_interaction_id": "interaction-1",
                        "status": "finished",
                        "started_at": "2026-01-01T00:00:00+00:00",
                        "ended_at": "2026-01-01T00:00:01+00:00",
                        "goal": "Load data",
                        "final_output_json": None,
                        "runtime_environment_json": {"host_name": "node-1"},
                        "telemetry_json": {"cpu_usage_percent": 12.5},
                    }
                ],
                "intentions": [
                    {
                        "intention_id": "intention-1",
                        "created_by_participant_id": "agent-1",
                        "created_by_interaction_id": "interaction-1",
                        "goal": "Load data",
                        "reasoning": None,
                        "confidence": "explicit",
                        "evidence_json": None,
                    }
                ],
                "task_executions": [
                    {
                        "task_exec_id": "task-1",
                        "task_id": "task-def-1",
                        "workflow_exec_id": "run-1",
                        "parent_task_exec_id": None,
                        "created_by_interaction_id": "interaction-1",
                        "assigned_to_participant_id": "tool-1",
                        "status": "completed",
                        "input_json": {"path": "input.csv"},
                        "output_json": {"path": "output.parquet"},
                        "input_relation_id": "relation-in",
                        "output_relation_id": "relation-out",
                        "started_at": "2026-01-01T00:00:00+00:00",
                        "ended_at": "2026-01-01T00:00:01+00:00",
                        "telemetry_json": {"memory_peak_mb": 40},
                        "runtime_environment_json": {"node_name": "node-1"},
                    }
                ],
                "interactions": [
                    {
                        "interaction_id": "interaction-1",
                        "workflow_exec_id": "run-1",
                        "source_participant_id": "agent-1",
                        "target_participant_id": "tool-1",
                        "type": "tool_invocation",
                        "related_task_exec_id": "task-1",
                        "based_on_intention_id": "intention-1",
                        "caused_by_interaction_id": None,
                        "payload_json": {"tool_name": "loader"},
                        "timestamp": "2026-01-01T00:00:00+00:00",
                    }
                ],
                "relations": [
                    {"relation_id": "relation-in", "name": "input"},
                    {"relation_id": "relation-out", "name": "output"},
                ],
            }
        )

        serialized = document.serialize(format="json")
        for field in (
            "root_interaction_id",
            "created_by_interaction_id",
            "assigned_to_participant_id",
            "input_relation_id",
            "output_relation_id",
            "runtime_environment",
            "memory_peak_mb",
        ):
            self.assertIn(field, serialized)


if __name__ == "__main__":
    unittest.main()
