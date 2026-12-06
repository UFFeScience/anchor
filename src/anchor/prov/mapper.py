"""Export Anchor's canonical SQLite provenance to W3C PROV.

The interactive explorer and Sailor read the participant-oriented SQLite
schema directly. This module is the optional, read-only interchange path for
users who also want a ``prov`` document or a Graphviz rendering.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from prov.dot import prov_to_dot
from prov.model import Namespace, PROV, ProvAgent, ProvDocument


ANCHOR = Namespace("anchor", "http://anchor.example.org/")
PARTICIPANT = Namespace("participant", "http://anchor.example.org/participant/")
CAPABILITY = Namespace("capability", "http://anchor.example.org/capability/")
WORKFLOW = Namespace("workflow", "http://anchor.example.org/workflow/")
TASK = Namespace("task", "http://anchor.example.org/task/")
INTERACTION = Namespace("interaction", "http://anchor.example.org/interaction/")
INTENTION = Namespace("intention", "http://anchor.example.org/intention/")
RELATION = Namespace("relation", "http://anchor.example.org/relation/")


def _json_value(value: str | None) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return value


def _attrs(namespace: Namespace, values: dict[str, Any]) -> dict[Any, Any]:
    result: dict[Any, Any] = {}
    for key, value in values.items():
        if value is None:
            continue
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False, sort_keys=True)
        result[namespace[key]] = value
    return result


def build_prov_document(workflow_data: dict[str, list[dict[str, Any]]]) -> ProvDocument:
    """Build a PROV document from canonical, row-shaped provenance data."""

    doc = ProvDocument()
    for namespace in (
        ANCHOR,
        PARTICIPANT,
        CAPABILITY,
        WORKFLOW,
        TASK,
        INTERACTION,
        INTENTION,
        RELATION,
    ):
        doc.add_namespace(namespace)

    participant_map: dict[str, Any] = {}
    for row in workflow_data.get("participants", []):
        participant_id = row["participant_id"]
        participant_type = row.get("type") or "participant"
        attrs = _attrs(
            PARTICIPANT,
            {
                "participant_id": participant_id,
                "type": participant_type,
                "name": row.get("name"),
                "description": row.get("description"),
                "supervisor_id": row.get("supervisor_id"),
                "model_config": _json_value(row.get("model_config_json")),
                "tool_schema": _json_value(row.get("tool_schema_json")),
            },
        )
        identifier = PARTICIPANT[participant_id]
        if participant_type in {"agent", "user", "system"}:
            participant_map[participant_id] = doc.agent(identifier, {"prov:label": row.get("name"), **attrs})
        else:
            participant_map[participant_id] = doc.entity(identifier, {"prov:label": row.get("name"), **attrs})

    for row in workflow_data.get("participants", []):
        supervisor = participant_map.get(row.get("supervisor_id"))
        child = participant_map.get(row["participant_id"])
        if supervisor is not None and isinstance(supervisor, ProvAgent) and isinstance(child, ProvAgent):
            doc.actedOnBehalfOf(child, supervisor)

    for row in workflow_data.get("capabilities", []):
        owner = participant_map.get(row.get("owner_participant_id"))
        target = participant_map.get(row.get("target_participant_id"))
        if owner is None or target is None:
            continue
        capability_attrs = _attrs(
            CAPABILITY,
            {
                "capability_id": row.get("capability_id"),
                "type": row.get("type"),
                "granted_at": row.get("granted_at"),
                "valid_from": row.get("valid_from"),
                "valid_until": row.get("valid_until"),
                "constraints": _json_value(row.get("constraints_json")),
                "evidence": _json_value(row.get("evidence_json")),
            },
        )
        if row.get("type") == "agent_access" and isinstance(owner, ProvAgent) and isinstance(target, ProvAgent):
            doc.actedOnBehalfOf(target, owner, other_attributes=capability_attrs)
        else:
            doc.wasAttributedTo(target, owner, other_attributes=capability_attrs)

    workflow_map: dict[str, Any] = {}
    for row in workflow_data.get("workflow_executions", []):
        workflow_id = row["workflow_exec_id"]
        attrs = _attrs(
            WORKFLOW,
            {
                "workflow_exec_id": workflow_id,
                "workflow_id": row.get("workflow_id"),
                "root_interaction_id": row.get("root_interaction_id"),
                "status": row.get("status"),
                "goal": row.get("goal"),
                "final_output": _json_value(row.get("final_output_json")),
                "runtime_environment": _json_value(row.get("runtime_environment_json")),
                "telemetry": _json_value(row.get("telemetry_json")),
            },
        )
        workflow_map[workflow_id] = doc.activity(
            WORKFLOW[workflow_id],
            row.get("started_at"),
            row.get("ended_at"),
            {"prov:label": f"Run {workflow_id[:8]}", **attrs},
        )

    intention_map: dict[str, Any] = {}
    for row in workflow_data.get("intentions", []):
        intention_id = row["intention_id"]
        intention_map[intention_id] = doc.entity(
            INTENTION[intention_id],
            {
                "prov:label": row.get("goal") or intention_id,
                **_attrs(
                    INTENTION,
                    {
                        "intention_id": intention_id,
                        "created_by_participant_id": row.get("created_by_participant_id"),
                        "created_by_interaction_id": row.get("created_by_interaction_id"),
                        "goal": row.get("goal"),
                        "reasoning": row.get("reasoning"),
                        "confidence": row.get("confidence"),
                        "evidence": _json_value(row.get("evidence_json")),
                    },
                ),
            },
        )
        creator = participant_map.get(row.get("created_by_participant_id"))
        if creator is not None:
            doc.wasAttributedTo(intention_map[intention_id], creator)

    task_map: dict[str, Any] = {}
    for row in workflow_data.get("task_executions", []):
        task_id = row["task_exec_id"]
        task_attrs = _attrs(
            TASK,
            {
                "task_exec_id": task_id,
                "task_id": row.get("task_id"),
                "status": row.get("status"),
                "parent_task_exec_id": row.get("parent_task_exec_id"),
                "created_by_interaction_id": row.get("created_by_interaction_id"),
                "assigned_to_participant_id": row.get("assigned_to_participant_id"),
                "input": _json_value(row.get("input_json")),
                "output": _json_value(row.get("output_json")),
                "input_relation_id": row.get("input_relation_id"),
                "output_relation_id": row.get("output_relation_id"),
                "telemetry": _json_value(row.get("telemetry_json")),
                "runtime_environment": _json_value(row.get("runtime_environment_json")),
            },
        )
        task_map[task_id] = doc.activity(
            TASK[task_id],
            row.get("started_at"),
            row.get("ended_at"),
            {"prov:label": f"Task {task_id[:8]}", **task_attrs},
        )
        assigned = participant_map.get(row.get("assigned_to_participant_id"))
        if assigned is not None:
            doc.wasAssociatedWith(task_map[task_id], assigned)
        parent = task_map.get(row.get("parent_task_exec_id"))
        if parent is not None:
            doc.wasInformedBy(task_map[task_id], parent)

    interaction_map: dict[str, Any] = {}
    for row in workflow_data.get("interactions", []):
        interaction_id = row["interaction_id"]
        interaction = doc.activity(
            INTERACTION[interaction_id],
            row.get("timestamp"),
            None,
            {
                "prov:label": f"{row.get('type', 'interaction')}:{interaction_id[:8]}",
                **_attrs(
                    INTERACTION,
                    {
                        "interaction_id": interaction_id,
                        "workflow_exec_id": row.get("workflow_exec_id"),
                        "source_participant_id": row.get("source_participant_id"),
                        "target_participant_id": row.get("target_participant_id"),
                        "type": row.get("type"),
                        "related_task_exec_id": row.get("related_task_exec_id"),
                        "based_on_intention_id": row.get("based_on_intention_id"),
                        "caused_by_interaction_id": row.get("caused_by_interaction_id"),
                        "payload": _json_value(row.get("payload_json")),
                    },
                ),
            },
        )
        interaction_map[interaction_id] = interaction
        source = participant_map.get(row.get("source_participant_id"))
        target = participant_map.get(row.get("target_participant_id"))
        if source is not None:
            doc.wasAssociatedWith(interaction, source)
        if target is not None:
            if row.get("type") == "tool_invocation":
                doc.used(interaction, target)
            else:
                doc.wasAssociatedWith(interaction, target)
        related_task = task_map.get(row.get("related_task_exec_id"))
        if related_task is not None:
            doc.wasInformedBy(interaction, related_task)
        intention = intention_map.get(row.get("based_on_intention_id"))
        if intention is not None:
            doc.used(interaction, intention)
        cause = interaction_map.get(row.get("caused_by_interaction_id"))
        if cause is not None:
            doc.wasInformedBy(interaction, cause)
        workflow = workflow_map.get(row.get("workflow_exec_id"))
        if workflow is not None and row.get("caused_by_interaction_id") is None:
            doc.wasGeneratedBy(workflow, interaction)

    for row in workflow_data.get("task_executions", []):
        created_by = interaction_map.get(row.get("created_by_interaction_id"))
        task = task_map.get(row["task_exec_id"])
        if created_by is not None and task is not None:
            doc.wasInformedBy(task, created_by)

    for row in workflow_data.get("intentions", []):
        created_by = interaction_map.get(row.get("created_by_interaction_id"))
        intention = intention_map.get(row["intention_id"])
        if created_by is not None and intention is not None:
            doc.wasGeneratedBy(intention, created_by)

    for row in workflow_data.get("relations", []):
        relation_id = row["relation_id"]
        relation = doc.entity(
            RELATION[relation_id],
            {"prov:label": row.get("name") or relation_id, **_attrs(RELATION, row)},
        )
        for task_row in workflow_data.get("task_executions", []):
            if task_row.get("input_relation_id") == relation_id:
                task = task_map.get(task_row["task_exec_id"])
                if task is not None:
                    doc.used(task, relation)
            if task_row.get("output_relation_id") == relation_id:
                task = task_map.get(task_row["task_exec_id"])
                if task is not None:
                    doc.wasGeneratedBy(relation, task)

    return doc


def _load_snapshot(path: Path, workflow_exec_id: str | None = None) -> dict[str, list[dict[str, Any]]]:
    if path.suffix.lower() != ".sqlite":
        raise ValueError("Anchor's canonical PROV exporter expects a .sqlite database; JSON/TinyDB is no longer supported.")
    if not path.exists():
        raise FileNotFoundError(f"SQLite provenance database not found: {path}")
    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        required = {"participants", "interactions", "task_executions", "workflow_executions"}
        if not required.issubset(tables):
            raise RuntimeError("The selected file is not an Anchor canonical provenance database.")
        where = "WHERE workflow_exec_id = ?" if workflow_exec_id else ""
        params = (workflow_exec_id,) if workflow_exec_id else ()
        result: dict[str, list[dict[str, Any]]] = {}
        for table in ("participants", "capabilities", "intentions", "relations"):
            result[table] = [dict(row) for row in connection.execute(f"SELECT * FROM {table}").fetchall()]
        result["workflow_executions"] = [dict(row) for row in connection.execute(f"SELECT * FROM workflow_executions {where}", params).fetchall()]
        if not result["workflow_executions"]:
            if workflow_exec_id:
                raise KeyError(f"Workflow execution not found: {workflow_exec_id}")
            raise KeyError("Database contains no workflow executions")
        selected_ids = tuple(row["workflow_exec_id"] for row in result["workflow_executions"])
        placeholders = ",".join("?" for _ in selected_ids)
        result["task_executions"] = [dict(row) for row in connection.execute(f"SELECT * FROM task_executions WHERE workflow_exec_id IN ({placeholders})", selected_ids).fetchall()]
        result["interactions"] = [dict(row) for row in connection.execute(f"SELECT * FROM interactions WHERE workflow_exec_id IN ({placeholders}) ORDER BY timestamp, interaction_id", selected_ids).fetchall()]
    return result


def anchor2prov(path: str | Path | None = None, workflow_exec_id: str | None = None) -> ProvDocument:
    """Read a canonical SQLite database and return its PROV document."""

    if path is None:
        configured = os.getenv("ANCHOR_DB_PATH")
        path = Path(configured) if configured else Path(os.getenv("ANCHOR_OUTPUT_PATH", ".anchor")) / "workflow_db.sqlite"
    return build_prov_document(_load_snapshot(Path(path).expanduser(), workflow_exec_id))


def _main() -> None:
    configured = os.getenv("ANCHOR_DB_PATH")
    database_path = Path(configured) if configured else Path(os.getenv("ANCHOR_OUTPUT_PATH", ".anchor")) / "workflow_db.sqlite"
    document = anchor2prov(database_path)
    output_dir = database_path.parent
    output_dir.mkdir(parents=True, exist_ok=True)
    document.serialize(output_dir / "prov.json")
    dot = prov_to_dot(document, direction="LR", show_element_attributes=False, show_relation_attributes=False)
    dot.set_ratio("compress")
    dot.set_ranksep("0.1")
    dot.set_nodesep("0.1")
    dot.write_png(output_dir / "workflow_prov.png")


if __name__ == "__main__":
    _main()
