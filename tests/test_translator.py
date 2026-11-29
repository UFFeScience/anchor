import json
from types import SimpleNamespace
import tempfile
import unittest
from pathlib import Path

from opentelemetry.sdk.resources import Resource

from anchor.model.provenance import InteractionType, ParticipantType, TaskStatus
from anchor.telemetry.span_inventory import build_inventory, write_inventory
from anchor.telemetry.translator import SpanTranslator


class FakeSpan:
    _next_id = 100

    def __init__(self, name, kind="", *, parent=None, attributes=None, resource=None, start=1, end=2):
        FakeSpan._next_id += 1
        self.name = name
        self.start_time = start * 1_000_000
        self.end_time = end * 1_000_000
        self.parent = parent
        self.span_id = FakeSpan._next_id
        self.context = SimpleNamespace(trace_id=77, span_id=self.span_id)
        self.attributes = {
            "openinference.span.kind": kind,
            **(attributes or {}),
        }
        self.resource = resource or Resource({"service.name": "test-workflow", "host.name": "laptop"})
        self.status = SimpleNamespace(status_code="OK", description=None)


def handoff_schema(name):
    return {
        "response_format": {
            "json_schema": {
                "schema": {
                    "anyOf": [
                        {
                            "properties": {
                                "name": {"const": name},
                                "parameters": {"title": "HandoffSchema"},
                            }
                        }
                    ]
                }
            }
        }
    }


class TranslatorTests(unittest.TestCase):
    def setUp(self):
        root = FakeSpan(
            "workflow",
            attributes={
                "input.value": "Find subtrees",
                "output.value": "done",
            },
        )
        orchestrator = FakeSpan(
            "orchestrator-run",
            "AGENT",
            parent=root,
            attributes={
                "agent.name": "orchestrator",
                "input.value": {
                    "tools": [
                        {
                            "name": "mafft_aligner",
                            "description": "Align sequences",
                            "input_schema": {"type": "object"},
                        }
                    ]
                },
                "llm.invocation_parameters": json.dumps(handoff_schema("msa_agent")),
            },
            start=1,
            end=10,
        )
        handoff = FakeSpan(
            "handoff",
            "TOOL",
            parent=orchestrator,
            attributes={
                "metadata.class_name": "IsolatedHandoffTool",
                "tool.name": "msa_agent",
                "input.value": "Align the sequences",
            },
            start=2,
            end=3,
        )
        msa_agent = FakeSpan(
            "msa-run",
            "AGENT",
            parent=handoff,
            attributes={"agent.name": "msa_agent"},
            start=3,
            end=8,
        )
        model = FakeSpan(
            "chat-completion",
            "LLM",
            parent=msa_agent,
            attributes={
                "llm.provider": "groq",
                "llm.model_name": "gpt-oss-120b",
                "llm.token_count.prompt": 10,
                "llm.token_count.completion": 5,
                "llm.token_count.total": 15,
                "input.value": {"messages": [{"role": "user", "content": "align"}]},
                "output.value": {"content": "call tool"},
            },
            start=4,
            end=5,
        )
        tool = FakeSpan(
            "mafft_sequence_alignment",
            "TOOL",
            parent=msa_agent,
            attributes={
                "tool.name": "mafft_aligner",
                "input.value": {"path": "/tmp/input.fasta"},
                "output.value": {"path": "/tmp/output.fasta"},
            },
            start=6,
            end=7,
        )
        self.spans = [root, orchestrator, handoff, msa_agent, model, tool]

    def test_agent_spans_create_participants_not_tasks(self):
        bundle = SpanTranslator().translate_trace(self.spans)

        self.assertEqual(len(bundle.task_executions), 1)
        self.assertEqual(bundle.task_executions[0].status, TaskStatus.completed)
        names = {participant.name: participant.type for participant in bundle.participants}
        self.assertEqual(names["msa_agent"], ParticipantType.agent)
        self.assertEqual(names["orchestrator"], ParticipantType.agent)

    def test_handoff_is_delegation_and_not_a_tool_participant_or_task(self):
        bundle = SpanTranslator().translate_trace(self.spans)

        delegations = [item for item in bundle.interactions if item.type == InteractionType.delegation]
        self.assertEqual(len(delegations), 1)
        self.assertEqual(delegations[0].payload.goal, "Align the sequences")
        self.assertNotIn("HandoffTool", {participant.name for participant in bundle.participants})
        self.assertNotIn(
            (ParticipantType.tool, "msa_agent"),
            {(participant.type, participant.name) for participant in bundle.participants},
        )

    def test_capabilities_are_declared_only_on_agent_or_llm_spans(self):
        bundle = SpanTranslator().translate_trace(self.spans)

        capability_targets = {
            next(participant.name for participant in bundle.participants if participant.participant_id == capability.target_participant_id)
            for capability in bundle.capabilities
        }
        self.assertIn("mafft_aligner", capability_targets)
        self.assertIn("msa_agent", capability_targets)
        msa = next(participant for participant in bundle.participants if participant.name == "msa_agent")
        orchestrator = next(participant for participant in bundle.participants if participant.name == "orchestrator")
        self.assertEqual(msa.supervisor_id, orchestrator.participant_id)

    def test_handoff_schema_in_agent_tools_is_agent_capability(self):
        agent = self.spans[1]
        agent.attributes["input.value"]["tools"].append(
            {
                "name": "tree_agent",
                "input_schema": {"title": "HandoffSchema", "type": "object"},
            }
        )

        bundle = SpanTranslator().translate_trace(self.spans)
        tree = next(participant for participant in bundle.participants if participant.name == "tree_agent")
        orchestrator = next(participant for participant in bundle.participants if participant.name == "orchestrator")
        capability = next(
            item for item in bundle.capabilities if item.target_participant_id == tree.participant_id
        )

        self.assertEqual(capability.type.value, "agent_access")
        self.assertEqual(tree.supervisor_id, orchestrator.participant_id)

    def test_model_call_is_on_model_interaction(self):
        bundle = SpanTranslator().translate_trace(self.spans)

        model_interactions = [item for item in bundle.interactions if item.type == InteractionType.model_invocation]
        self.assertEqual(len(model_interactions), 1)
        self.assertEqual(model_interactions[0].payload.model_call.model.model_name, "gpt-oss-120b")
        self.assertEqual(model_interactions[0].payload.model_call.metrics.total_tokens, 15)

    def test_workflow_output_keeps_final_assistant_response(self):
        self.spans[0].attributes["output.value"] = {
            "context": {},
            "output": [
                {"role": "user", "content": [{"type": "text", "text": "start"}]},
                {"role": "tool", "content": [{"type": "text", "text": "tool result"}]},
                {"role": "assistant", "content": [{"type": "text", "text": "path=/tmp/result.json"}]},
            ],
        }

        bundle = SpanTranslator().translate_trace(self.spans)

        self.assertEqual(bundle.workflow_execution.final_output, "path=/tmp/result.json")

    def test_model_payload_is_compact_and_structured(self):
        model = self.spans[-2]
        model.attributes["input.value"] = {
            "input": [{"role": "user", "content": [{"type": "text", "text": "align"}]}],
            "max_tokens": 1024,
            "tools": [{"name": "mafft_aligner", "description": "Align", "input_schema": {"type": "object"}}],
        }
        model.attributes["output.value"] = {"content": [{"type": "text", "text": "call tool"}]}

        bundle = SpanTranslator().translate_trace(self.spans)
        model_call = next(
            item.payload.model_call
            for item in bundle.interactions
            if item.type == InteractionType.model_invocation
        )

        self.assertEqual(model_call.input["messages"][0], {"role": "user", "content": "align"})
        self.assertEqual(model_call.input["tools"][0]["name"], "mafft_aligner")
        self.assertNotIn("max_tokens", model_call.input)
        self.assertEqual(model_call.output, {"text": "call tool"})

    def test_interactions_follow_participant_causal_sequence(self):
        orchestrator_model = FakeSpan(
            "orchestrator-chat",
            "LLM",
            parent=self.spans[1],
            attributes={"llm.model_name": "gpt-oss-120b"},
            start=1.5,
            end=1.8,
        )
        bundle = SpanTranslator().translate_trace([*self.spans, orchestrator_model])

        models = [item for item in bundle.interactions if item.type == InteractionType.model_invocation]
        delegation = next(item for item in bundle.interactions if item.type == InteractionType.delegation)
        tool = next(item for item in bundle.interactions if item.type == InteractionType.tool_invocation)

        self.assertEqual(delegation.caused_by_interaction_id, models[0].interaction_id)
        self.assertEqual(models[1].caused_by_interaction_id, delegation.interaction_id)
        self.assertEqual(tool.caused_by_interaction_id, models[1].interaction_id)

    def test_think_generates_intention_used_by_following_model_call(self):
        think = FakeSpan(
            "think",
            "TOOL",
            parent=self.spans[1],
            attributes={
                "tool.name": "think",
                "input.value": {"thoughts": "Validate the input before delegating."},
                "output.value": "OK",
            },
            start=1.5,
            end=1.6,
        )
        following_model = FakeSpan(
            "orchestrator-follow-up",
            "LLM",
            parent=self.spans[1],
            attributes={"llm.model_name": "gpt-oss-120b"},
            start=1.7,
            end=1.8,
        )

        bundle = SpanTranslator().translate_trace([*self.spans, think, following_model])
        think_interaction = next(
            item
            for item in bundle.interactions
            if item.type == InteractionType.tool_invocation
            and item.payload
            and item.payload.tool_name == "think"
        )
        intention = next(item for item in bundle.intentions)
        follow_up = next(
            item
            for item in bundle.interactions
            if item.type == InteractionType.model_invocation
            and item.caused_by_interaction_id == think_interaction.interaction_id
        )

        self.assertEqual(intention.created_by_interaction_id, think_interaction.interaction_id)
        self.assertIsNone(think_interaction.based_on_intention_id)
        self.assertEqual(follow_up.based_on_intention_id, intention.intention_id)

    def test_tool_io_becomes_relations_and_attribute_values(self):
        tool = self.spans[-1]
        tool.attributes["input.value"] = {
            "input": {"path": "/tmp/input.fasta", "options": {"threads": 2}},
            "options": None,
        }
        tool.attributes["output.value"] = {
            "result": {"alignment_path": "/tmp/alignment.fasta"}
        }

        bundle = SpanTranslator().translate_trace(self.spans)
        execution = bundle.task_executions[0]
        task = bundle.tasks[0]
        tool_interaction = next(
            item for item in bundle.interactions if item.type == InteractionType.tool_invocation
        )

        self.assertEqual(execution.input, {"path": "/tmp/input.fasta", "options": {"threads": 2}})
        self.assertEqual(execution.output, {"alignment_path": "/tmp/alignment.fasta"})
        self.assertEqual(tool_interaction.related_task_exec_id, execution.task_exec_id)
        self.assertEqual(execution.input_relation_id, task.input_relation_id)
        self.assertEqual(execution.output_relation_id, task.output_relation_id)
        self.assertEqual(len(bundle.relations), 2)
        self.assertEqual(
            {attribute.name for attribute in bundle.attributes},
            {"path", "options.threads", "alignment_path"},
        )
        self.assertEqual(len(bundle.attribute_values), 3)
        self.assertEqual(len(bundle.attribute_relations), 3)
        self.assertTrue(
            all(value.source_task_exec_id == execution.task_exec_id for value in bundle.attribute_values)
        )

    def test_inventory_redacts_sensitive_values_and_reports_candidates(self):
        self.spans[0].attributes["GROQ_API_KEY"] = "secret"
        inventory = build_inventory(self.spans)

        self.assertEqual(inventory["span_count"], len(self.spans))
        self.assertEqual(inventory["spans"][0]["attributes"]["GROQ_API_KEY"], "[REDACTED]")
        model_record = next(item for item in inventory["spans"] if item["kind"] == "LLM")
        self.assertEqual(model_record["attributes"]["llm.token_count.total"], 15)
        agent_record = next(item for item in inventory["spans"] if item["kind"] == "AGENT")
        self.assertTrue(agent_record["capability_candidates"])

        with tempfile.TemporaryDirectory() as directory:
            path = write_inventory(self.spans, Path(directory) / "spans.jsonl", append=False)
            self.assertTrue(path.exists())
            self.assertEqual(json.loads(path.read_text()) ["span_count"], len(self.spans))


if __name__ == "__main__":
    unittest.main()
