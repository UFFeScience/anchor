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
    Relation,
    Task,
    TaskExecution,
    TaskStatus,
    Workflow,
    WorkflowExecution,
)
from anchor.telemetry.persistence.provenance_sqlite import TracePersistence
from anchor.telemetry.translator import TraceSemanticBundle
from anchor.visualization.repository import ProvenanceRepository


class VisualizationRepositoryTests(unittest.TestCase):
    def test_reads_model_and_builds_graph_nodes(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "provenance.sqlite"
            workflow = Workflow(name="example")
            execution = WorkflowExecution(workflow_id=workflow.workflow_id, goal="run")
            agent = Participant(type=ParticipantType.agent, name="agent")
            tool = Participant(type=ParticipantType.tool, name="align")
            capability = Capability(
                owner_participant_id=agent.participant_id,
                target_participant_id=tool.participant_id,
                type=CapabilityType.tool_access,
            )
            relation = Relation(name="run_align.input")
            attribute = Attribute(name="path", data_type="string")
            task = Task(
                workflow_id=workflow.workflow_id,
                name="run_align",
                input_relation_id=relation.relation_id,
            )
            task_execution = TaskExecution(
                task_id=task.task_id,
                workflow_exec_id=execution.workflow_exec_id,
                assigned_to_participant_id=tool.participant_id,
                status=TaskStatus.completed,
                input={"path": "/tmp/input"},
                input_relation_id=relation.relation_id,
            )
            value = AttributeValue(
                attribute_id=attribute.attribute_id,
                value="/tmp/input",
                source_task_exec_id=task_execution.task_exec_id,
            )
            association = AttributeRelation(
                relation_id=relation.relation_id,
                attribute_id=attribute.attribute_id,
                attribute_value_id=value.attribute_value_id,
            )
            interaction = Interaction(
                workflow_exec_id=execution.workflow_exec_id,
                source_participant_id=agent.participant_id,
                target_participant_id=tool.participant_id,
                type=InteractionType.tool_invocation,
                related_task_exec_id=task_execution.task_exec_id,
                payload=InteractionPayload(tool_name="align"),
            )
            TracePersistence(db_path).persist(
                TraceSemanticBundle(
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
            )

            repository = ProvenanceRepository(db_path)
            workflows = repository.workflows()
            graph = repository.graph(workflows[0]["workflow_exec_id"])

            self.assertEqual(workflows[0]["label"], f"Run {execution.workflow_exec_id}"[:12])
            kinds = {node["data"]["kind"] for node in graph["nodes"]}
            self.assertTrue({"workflow", "participant", "task", "interaction", "relation", "attribute", "attribute_value"}.issubset(kinds))
            self.assertEqual(graph["counts"]["relations"], 1)
            self.assertEqual(graph["counts"]["capabilities"], 1)
            self.assertGreaterEqual(graph["counts"]["edges"], 4)
            interaction_node = next(node for node in graph["nodes"] if node["data"]["kind"] == "interaction")
            self.assertEqual(interaction_node["data"]["label"], "tool_invocation")
            interaction_id = interaction_node["data"]["id"]
            edge_pairs = {(edge["data"]["kind"], edge["data"]["source"], edge["data"]["target"]) for edge in graph["edges"]}
            self.assertIn(
                ("interaction_source", f"participant:{agent.participant_id}", interaction_id),
                edge_pairs,
            )
            self.assertIn(
                ("interaction_target", interaction_id, f"participant:{tool.participant_id}"),
                edge_pairs,
            )
            self.assertIn(
                ("capability_tool", f"participant:{agent.participant_id}", f"participant:{tool.participant_id}"),
                edge_pairs,
            )


if __name__ == "__main__":
    unittest.main()
