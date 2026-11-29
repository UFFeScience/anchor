import sqlite3
import tempfile
import unittest
from pathlib import Path

from anchor.model.provenance import (
    Attribute,
    AttributeRelation,
    AttributeValue,
    Capability,
    CapabilityType,
    Interaction,
    InteractionPayload,
    InteractionType,
    Participant,
    ParticipantType,
    Task,
    TaskExecution,
    TaskStatus,
    TaskTelemetry,
    Relation,
    Workflow,
    WorkflowExecution,
)
from anchor.telemetry.persistence.provenance_sqlite import TracePersistence
from anchor.telemetry.translator import TraceSemanticBundle


class ProvenancePersistenceTests(unittest.TestCase):
    def test_bundle_is_persisted_to_new_schema(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "provenance.sqlite"
            workflow = Workflow(name="example")
            execution = WorkflowExecution(workflow_id=workflow.workflow_id)
            execution.telemetry = TaskTelemetry(cpu_time_ms=1.5)
            agent = Participant(type=ParticipantType.agent, name="agent_a")
            tool = Participant(type=ParticipantType.tool, name="tool_a")
            capability = Capability(
                owner_participant_id=agent.participant_id,
                target_participant_id=tool.participant_id,
                type=CapabilityType.tool_access,
            )
            interaction = Interaction(
                workflow_exec_id=execution.workflow_exec_id,
                source_participant_id=agent.participant_id,
                target_participant_id=tool.participant_id,
                type=InteractionType.tool_invocation,
                payload=InteractionPayload(tool_name="tool_a", tool_arguments={"x": 1}),
            )
            task = Task(name="run_tool_a", workflow_id=workflow.workflow_id)
            relation = Relation(name="run_tool_a.input")
            attribute = Attribute(name="path", data_type="string")
            value = AttributeValue(
                attribute_id=attribute.attribute_id,
                value="/tmp/input",
                source_task_exec_id=None,
            )
            association = AttributeRelation(
                relation_id=relation.relation_id,
                attribute_id=attribute.attribute_id,
                attribute_value_id=value.attribute_value_id,
            )
            task.input_relation_id = relation.relation_id
            task_execution = TaskExecution(
                task_id=task.task_id,
                workflow_exec_id=execution.workflow_exec_id,
                created_by_interaction_id=interaction.interaction_id,
                assigned_to_participant_id=tool.participant_id,
                status=TaskStatus.completed,
                input={"x": 1},
                output={"ok": True},
                input_relation_id=relation.relation_id,
            )
            value.source_task_exec_id = task_execution.task_exec_id
            interaction.related_task_exec_id = task_execution.task_exec_id

            bundle = TraceSemanticBundle(
                workflow=workflow,
                workflow_execution=execution,
                participants=[agent, tool],
                capabilities=[capability],
                tasks=[task],
                task_executions=[task_execution],
                interactions=[interaction],
                relations=[relation],
                attributes=[attribute],
                attribute_values=[value],
                attribute_relations=[association],
            )
            TracePersistence(db_path).persist(bundle)

            with sqlite3.connect(db_path) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM workflows").fetchone()[0], 1)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM participants").fetchone()[0], 2)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM capabilities").fetchone()[0], 1)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM task_executions").fetchone()[0], 1)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM relations").fetchone()[0], 1)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM attributes").fetchone()[0], 1)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM attribute_values").fetchone()[0], 1)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM attribute_relations").fetchone()[0], 1)
                workflow_telemetry = connection.execute(
                    "SELECT telemetry_json FROM workflow_executions"
                ).fetchone()[0]
                self.assertIn("cpu_time_ms", workflow_telemetry)
                payload = connection.execute(
                    "SELECT payload_json FROM interactions"
                ).fetchone()[0]
                self.assertIn("tool_a", payload)


if __name__ == "__main__":
    unittest.main()
