import unittest
from uuid import uuid4

from anchor.model.provenance import (
    Attribute,
    AttributeRelation,
    AttributeValue,
    Capability,
    CapabilityType,
    Interaction,
    InteractionPayload,
    InteractionType,
    ModelCallConfiguration,
    ModelCallData,
    ModelCallMetrics,
    Participant,
    ParticipantType,
    Relation,
    RuntimeEnvironment,
    Task,
    TaskExecution,
    TaskStatus,
    TaskTelemetry,
    Workflow,
    WorkflowExecution,
)


class ProvenanceModelTests(unittest.TestCase):
    def test_participant_supports_model_config_alias(self) -> None:
        participant = Participant(
            type=ParticipantType.agent,
            name="msa_agent",
            model_config={"provider": "groq", "model_name": "gpt-oss-120b"},
        )

        self.assertEqual(participant.model_config_data.provider, "groq")
        self.assertEqual(participant.model_dump(by_alias=True)["model_config"]["model_name"], "gpt-oss-120b")

    def test_capability_connects_agent_to_tool_or_agent(self) -> None:
        owner = Participant(type=ParticipantType.agent, name="orchestrator")
        target = Participant(type=ParticipantType.tool, name="mafft_aligner")
        capability = Capability(
            owner_participant_id=owner.participant_id,
            target_participant_id=target.participant_id,
            type=CapabilityType.tool_access,
        )

        self.assertEqual(capability.owner_participant_id, owner.participant_id)
        self.assertEqual(capability.target_participant_id, target.participant_id)

    def test_task_contract_and_execution_share_relation_instances(self) -> None:
        workflow = Workflow(name="phylogenetic workflow")
        workflow_exec = WorkflowExecution(workflow_id=workflow.workflow_id)
        input_contract = Relation(name="sequence input")
        output_contract = Relation(name="alignment output")
        task = Task(
            workflow_id=workflow.workflow_id,
            name="multiple_sequence_alignment",
            input_relation_id=input_contract.relation_id,
            output_relation_id=output_contract.relation_id,
        )
        execution = TaskExecution(
            task_id=task.task_id,
            workflow_exec_id=workflow_exec.workflow_exec_id,
            input_relation_id=input_contract.relation_id,
            output_relation_id=output_contract.relation_id,
            status=TaskStatus.completed,
        )

        self.assertEqual(execution.task_id, task.task_id)
        self.assertEqual(execution.input_relation_id, input_contract.relation_id)

    def test_tool_interaction_creates_a_task_execution(self) -> None:
        workflow_exec_id = uuid4()
        agent = Participant(type=ParticipantType.agent, name="msa_agent")
        tool = Participant(type=ParticipantType.tool, name="mafft_aligner")
        interaction = Interaction(
            workflow_exec_id=workflow_exec_id,
            source_participant_id=agent.participant_id,
            target_participant_id=tool.participant_id,
            type=InteractionType.tool_invocation,
            payload=InteractionPayload(
                tool_name="mafft_aligner",
                tool_arguments={"input_path": "/tmp/input.fasta"},
            ),
        )
        task = Task(name="run_mafft")
        execution = TaskExecution(
            task_id=task.task_id,
            workflow_exec_id=workflow_exec_id,
            created_by_interaction_id=interaction.interaction_id,
            assigned_to_participant_id=tool.participant_id,
            telemetry=TaskTelemetry(cpu_time_ms=12.5, memory_peak_mb=32.0),
        )

        self.assertEqual(execution.created_by_interaction_id, interaction.interaction_id)
        self.assertEqual(execution.assigned_to_participant_id, tool.participant_id)

    def test_model_invocation_is_structured_payload_not_task(self) -> None:
        interaction = Interaction(
            workflow_exec_id=uuid4(),
            source_participant_id=uuid4(),
            type=InteractionType.model_invocation,
            payload=InteractionPayload(
                model_call=ModelCallData(
                    input={"messages": [{"role": "user", "content": "align"}]},
                    output={"content": "done"},
                    model=ModelCallConfiguration(provider="groq", model_name="gpt-oss-120b"),
                    metrics=ModelCallMetrics(total_tokens=120),
                )
            ),
        )

        self.assertIsNotNone(interaction.payload.model_call)
        self.assertEqual(interaction.payload.model_call.metrics.total_tokens, 120)

    def test_runtime_environment_is_explicit_on_workflow_and_task(self) -> None:
        runtime = RuntimeEnvironment(
            execution_mode="local",
            host_name="laptop",
            os_type="darwin",
            architecture="arm64",
            cloud_provider=None,
        )
        workflow_exec = WorkflowExecution(workflow_id=uuid4(), runtime_environment=runtime)
        execution = TaskExecution(
            task_id=uuid4(),
            workflow_exec_id=workflow_exec.workflow_exec_id,
            runtime_environment=runtime,
        )

        self.assertEqual(workflow_exec.runtime_environment.host_name, "laptop")
        self.assertEqual(execution.runtime_environment.execution_mode.value, "local")

    def test_relation_attributes_can_be_reused_by_another_task(self) -> None:
        relation = Relation(name="alignment output")
        attribute = Attribute(name="alignment_path", data_type="path")
        value = AttributeValue(
            attribute_id=attribute.attribute_id,
            value="/data/alignment.fasta",
            source_task_exec_id=uuid4(),
        )
        membership = AttributeRelation(
            relation_id=relation.relation_id,
            attribute_id=attribute.attribute_id,
            attribute_value_id=value.attribute_value_id,
        )

        self.assertEqual(membership.relation_id, relation.relation_id)
        self.assertEqual(membership.attribute_value_id, value.attribute_value_id)


if __name__ == "__main__":
    unittest.main()
