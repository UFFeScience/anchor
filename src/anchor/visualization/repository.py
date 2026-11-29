"""Read-only SQLite adapter used by the provenance explorer."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Iterable


def default_database_path() -> Path:
    configured = os.getenv("ANCHOR_DB_PATH")
    if configured:
        return Path(configured).expanduser()
    return (Path(os.getenv("ANCHOR_OUTPUT_PATH", ".anchor")) / "workflow_db.sqlite").expanduser()


def available_database_paths(root: str | Path | None = None) -> list[Path]:
    base = Path(root or os.getenv("ANCHOR_OUTPUT_PATH", ".anchor")).expanduser()
    if not base.exists():
        return []
    paths = {*base.rglob("provenance.sqlite"), *base.rglob("workflow_db.sqlite")}
    return sorted(paths)


def _json_value(value: str | None) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return value


def _row(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def _node(kind: str, identifier: str, label: str, **data: Any) -> dict[str, Any]:
    data.pop("label", None)
    return {"data": {"id": f"{kind}:{identifier}", "kind": kind, **data, "label": label}}


def _edge(kind: str, source: str, target: str, label: str | None = None, **data: Any) -> dict[str, Any]:
    edge = {"data": {"id": f"{kind}:{source}:{target}", "kind": kind, "source": source, "target": target}}
    if label:
        edge["data"]["label"] = label
    edge["data"].update(data)
    return edge


def _short_label(value: Any, limit: int = 64) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else f"{text[: limit - 1].rstrip()}…"


def _value_label(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return _short_label(json.dumps(value, ensure_ascii=False, sort_keys=True), 48)
    return _short_label(value, 48)


# Keep graph labels identical to ``InteractionType`` values.  The visualizer
# is a view of the provenance model, so a friendly alias such as ``LLM`` or
# ``Tool call`` would hide the semantic type users need to inspect.
_INTERACTION_LABELS = {
    interaction_type: interaction_type
    for interaction_type in (
        "delegation",
        "tool_invocation",
        "model_invocation",
        "message",
        "negotiation",
        "reflection",
        "observation",
    )
}


class ProvenanceRepository:
    """Read-only repository for the participant-oriented SQLite schema."""

    def __init__(self, database_path: str | Path | None = None) -> None:
        self.database_path = Path(database_path or default_database_path()).expanduser()

    def _connect(self) -> sqlite3.Connection:
        if not self.database_path.exists():
            candidates = available_database_paths(self.database_path.parent)
            hint = f" Available databases: {', '.join(map(str, candidates[:8]))}" if candidates else ""
            raise FileNotFoundError(f"SQLite provenance database not found: {self.database_path}.{hint}")
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 2000")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "participants" not in tables or "workflow_executions" not in tables:
            connection.close()
            raise RuntimeError(
                "The selected database is not an Anchor provenance database. "
                "Run the workflow with ANCHOR_DB_PATH."
            )
        return connection

    def workflows(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT we.*, w.name AS workflow_name, w.description AS workflow_description
                FROM workflow_executions AS we
                JOIN workflows AS w ON w.workflow_id = we.workflow_id
                ORDER BY we.started_at DESC
                """
            ).fetchall()
        result = []
        for row in rows:
            item = _row(row)
            for key in ("final_output_json", "aggregated_model_metrics_json", "telemetry_json", "runtime_environment_json"):
                item[key.removesuffix("_json")] = _json_value(item.pop(key, None))
            item["label"] = f"Run {item['workflow_exec_id'][:8]}"
            result.append(item)
        return result

    def graph(self, workflow_exec_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            workflow = connection.execute(
                """
                SELECT we.*, w.name AS workflow_name, w.description AS workflow_description
                FROM workflow_executions AS we
                JOIN workflows AS w ON w.workflow_id = we.workflow_id
                WHERE we.workflow_exec_id = ?
                """,
                (workflow_exec_id,),
            ).fetchone()
            if workflow is None:
                raise KeyError(f"Workflow execution not found: {workflow_exec_id}")
            task_rows = connection.execute(
                """
                SELECT te.*, t.name AS task_name, t.description AS task_description
                FROM task_executions AS te
                JOIN tasks AS t ON t.task_id = te.task_id
                WHERE te.workflow_exec_id = ?
                ORDER BY te.started_at, te.task_exec_id
                """,
                (workflow_exec_id,),
            ).fetchall()
            interaction_rows = connection.execute(
                "SELECT * FROM interactions WHERE workflow_exec_id = ? ORDER BY timestamp, interaction_id",
                (workflow_exec_id,),
            ).fetchall()
            participant_rows = connection.execute(
                "SELECT * FROM participants ORDER BY type, name, participant_id"
            ).fetchall()
            capability_rows = connection.execute(
                "SELECT * FROM capabilities ORDER BY owner_participant_id, target_participant_id, capability_id"
            ).fetchall()
            intention_rows = connection.execute(
                "SELECT * FROM intentions ORDER BY timestamp, intention_id"
            ).fetchall()
            relation_ids = {
                relation_id
                for row in task_rows
                for relation_id in (row["input_relation_id"], row["output_relation_id"])
                if relation_id
            }
            relations = self._fetch_by_ids(connection, "relations", "relation_id", relation_ids)
            attribute_relation_rows = self._fetch_attribute_relations(connection, relation_ids)
            attribute_ids = {row["attribute_id"] for row in attribute_relation_rows}
            value_ids = {row["attribute_value_id"] for row in attribute_relation_rows if row["attribute_value_id"]}
            attributes = self._fetch_by_ids(connection, "attributes", "attribute_id", attribute_ids)
            values = self._fetch_by_ids(connection, "attribute_values", "attribute_value_id", value_ids)

        # Participants are shared across executions. Keep this graph scoped to
        # the selected workflow while retaining declared tools/subagents for
        # the hierarchy view, even when they were not invoked in this run.
        active_participant_ids = {
            participant_id
            for row in interaction_rows
            for participant_id in (row["source_participant_id"], row["target_participant_id"])
            if participant_id
        }
        active_participant_ids.update(
            row["assigned_to_participant_id"]
            for row in task_rows
            if row["assigned_to_participant_id"]
        )
        changed = True
        while changed:
            changed = False
            for row in capability_rows:
                if row["owner_participant_id"] in active_participant_ids and row["target_participant_id"] not in active_participant_ids:
                    active_participant_ids.add(row["target_participant_id"])
                    changed = True
            for row in participant_rows:
                if row["participant_id"] in active_participant_ids and row["supervisor_id"] and row["supervisor_id"] not in active_participant_ids:
                    active_participant_ids.add(row["supervisor_id"])
                    changed = True
        participant_rows = [row for row in participant_rows if row["participant_id"] in active_participant_ids]
        capability_rows = [
            row for row in capability_rows
            if row["owner_participant_id"] in active_participant_ids
            and row["target_participant_id"] in active_participant_ids
        ]

        workflow_data = _row(workflow)
        for key in ("final_output_json", "aggregated_model_metrics_json", "telemetry_json", "runtime_environment_json"):
            workflow_data[key.removesuffix("_json")] = _json_value(workflow_data.pop(key, None))

        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        edge_ids: set[str] = set()

        def add_edge(edge: dict[str, Any]) -> None:
            edge_id = edge["data"]["id"]
            if edge_id not in edge_ids:
                edge_ids.add(edge_id)
                edges.append(edge)

        nodes.append(_node("workflow", workflow_exec_id, f"Run {workflow_exec_id[:8]}", **workflow_data))
        participant_ids = {row["participant_id"] for row in participant_rows}
        participant_names = {row["participant_id"]: row["name"] for row in participant_rows}
        for row in participant_rows:
            data = _row(row)
            data["model_config"] = _json_value(data.pop("model_config_json"))
            data["tool_schema"] = _json_value(data.pop("tool_schema_json"))
            nodes.append(_node("participant", data["participant_id"], data["name"], **data))
            if data.get("supervisor_id") in participant_ids:
                add_edge(_edge("supervisor", f"participant:{data['supervisor_id']}", f"participant:{data['participant_id']}", "supervises"))
        for row in capability_rows:
            owner, target = row["owner_participant_id"], row["target_participant_id"]
            if owner not in participant_ids or target not in participant_ids:
                continue
            capability_type = row["type"] or "capability"
            edge_kind = "capability_agent" if capability_type == "agent_access" else "capability_tool"
            add_edge(
                _edge(
                    edge_kind,
                    f"participant:{owner}",
                    f"participant:{target}",
                    capability_type,
                    capability_id=row["capability_id"],
                )
            )
        for row in participant_rows:
            if row["type"] == "agent" and not row["supervisor_id"]:
                add_edge(_edge("workflow_participant", f"workflow:{workflow_exec_id}", f"participant:{row['participant_id']}", "owner"))

        task_ids = {row["task_exec_id"] for row in task_rows}
        for row in task_rows:
            data = _row(row)
            for key in ("input_json", "output_json", "telemetry_json", "runtime_environment_json"):
                data[key.removesuffix("_json")] = _json_value(data.pop(key, None))
            label = data.pop("task_name") or f"Task {data['task_exec_id'][:8]}"
            data["description"] = data.pop("task_description")
            data["label_detail"] = _short_label(data.get("input"), 120)
            nodes.append(_node("task", data["task_exec_id"], label, **data))
            if data.get("parent_task_exec_id") in task_ids:
                add_edge(_edge("parent_task", f"task:{data['parent_task_exec_id']}", f"task:{data['task_exec_id']}", "child task"))
            if data.get("created_by_interaction_id"):
                add_edge(_edge("task_created_by", f"interaction:{data['created_by_interaction_id']}", f"task:{data['task_exec_id']}", "creates"))
            if data.get("assigned_to_participant_id") in participant_ids:
                add_edge(_edge("assigned_to", f"task:{data['task_exec_id']}", f"participant:{data['assigned_to_participant_id']}", "assigned"))
            for direction in ("input", "output"):
                relation_id = data.get(f"{direction}_relation_id")
                if relation_id in relations:
                    add_edge(_edge(f"task_{direction}_relation", f"task:{data['task_exec_id']}", f"relation:{relation_id}", direction))

        interaction_ids = {row["interaction_id"] for row in interaction_rows}
        intention_ids = {
            intention_id
            for row in interaction_rows
            for intention_id in (row["based_on_intention_id"],)
            if intention_id
        }
        intention_ids.update(
            row["intention_id"]
            for row in intention_rows
            if row["created_by_interaction_id"]
            and row["created_by_interaction_id"] in interaction_ids
        )
        for row in intention_rows:
            if row["intention_id"] not in intention_ids:
                continue
            data = _row(row)
            data["evidence"] = _json_value(data.pop("evidence_json"))
            data["created_by_participant_name"] = participant_names.get(data.get("created_by_participant_id"))
            data["created_by_interaction_label"] = next(
                (
                    interaction_row["type"]
                    for interaction_row in interaction_rows
                    if interaction_row["interaction_id"] == data.get("created_by_interaction_id")
                ),
                None,
            )
            nodes.append(_node("intention", data["intention_id"], _short_label(data.get("goal") or "Intention", 52), **data))
        for index, row in enumerate(interaction_rows, 1):
            data = _row(row)
            data["payload"] = _json_value(data.pop("payload_json"))
            data["sequence"] = index
            interaction_label = _INTERACTION_LABELS.get(data.get("type"), data.get("type") or "Interaction")
            data["source_participant_name"] = participant_names.get(data.get("source_participant_id"))
            data["target_participant_name"] = participant_names.get(data.get("target_participant_id"))
            # The displayed label is the model enum value itself. Sequence is
            # retained in ``data.sequence`` and can be inspected on click.
            nodes.append(_node("interaction", data["interaction_id"], interaction_label, **data))
            source, target = data.get("source_participant_id"), data.get("target_participant_id")
            # An interaction is the causal event between participants.  Keep
            # it in the path instead of drawing a direct participant→participant
            # edge; otherwise the graph suggests that the message/delegation
            # itself did not happen.
            if source in participant_ids:
                add_edge(
                    _edge(
                        "interaction_source",
                        f"participant:{source}",
                        f"interaction:{data['interaction_id']}",
                        "source",
                        interaction_id=data["interaction_id"],
                    )
                )
            if target in participant_ids:
                add_edge(
                    _edge(
                        "interaction_target",
                        f"interaction:{data['interaction_id']}",
                        f"participant:{target}",
                        "target",
                        interaction_id=data["interaction_id"],
                    )
                )
            if data.get("related_task_exec_id") in task_ids:
                add_edge(_edge("related_task", f"interaction:{data['interaction_id']}", f"task:{data['related_task_exec_id']}"))
            if data.get("caused_by_interaction_id") in interaction_ids:
                add_edge(_edge("caused_by", f"interaction:{data['caused_by_interaction_id']}", f"interaction:{data['interaction_id']}"))
            if data.get("based_on_intention_id") in intention_ids:
                add_edge(_edge("based_on", f"intention:{data['based_on_intention_id']}", f"interaction:{data['interaction_id']}"))

        for row in intention_rows:
            if row["intention_id"] not in intention_ids:
                continue
            if row["created_by_interaction_id"] in interaction_ids:
                add_edge(
                    _edge(
                        "generates",
                        f"interaction:{row['created_by_interaction_id']}",
                        f"intention:{row['intention_id']}",
                        "generates",
                    )
                )

        for row in relations.values():
            data = _row(row)
            nodes.append(_node("relation", data["relation_id"], data["name"], **data))
        attributes_by_id: dict[str, dict[str, Any]] = {}
        for row in attributes.values():
            data = _row(row)
            attributes_by_id[data["attribute_id"]] = data
            nodes.append(_node("attribute", data["attribute_id"], data["name"], **data))
        values_by_id: dict[str, dict[str, Any]] = {}
        for row in values.values():
            data = _row(row)
            data["value"] = _json_value(data.pop("value_json"))
            values_by_id[data["attribute_value_id"]] = data
            nodes.append(_node("attribute_value", data["attribute_value_id"], _value_label(data["value"]), **data))
        for row in attribute_relation_rows:
            relation_id, attribute_id, value_id = row["relation_id"], row["attribute_id"], row["attribute_value_id"]
            if relation_id in relations and attribute_id in attributes_by_id:
                add_edge(_edge("relation_attribute", f"relation:{relation_id}", f"attribute:{attribute_id}", "contains"))
            if attribute_id in attributes_by_id and value_id in values_by_id:
                add_edge(_edge("attribute_value", f"attribute:{attribute_id}", f"attribute_value:{value_id}", "value"))

        root_interaction_id = workflow_data.get("root_interaction_id")
        if root_interaction_id in interaction_ids:
            add_edge(_edge("root", f"workflow:{workflow_exec_id}", f"interaction:{root_interaction_id}", "root interaction"))

        return {
            "workflow": workflow_data,
            "nodes": nodes,
            "edges": edges,
            "counts": {
                "nodes": len(nodes),
                "edges": len(edges),
                "participants": len(participant_rows),
                "capabilities": len(capability_rows),
                "tasks": len(task_rows),
                "interactions": len(interaction_rows),
                "intentions": len(intention_ids),
                "relations": len(relations),
                "attributes": len(attributes_by_id),
                "attribute_values": len(values_by_id),
            },
        }

    @staticmethod
    def _fetch_by_ids(connection: sqlite3.Connection, table: str, column: str, identifiers: Iterable[str]) -> dict[str, sqlite3.Row]:
        identifiers = set(identifiers)
        if not identifiers:
            return {}
        placeholders = ",".join("?" for _ in identifiers)
        rows = connection.execute(f"SELECT * FROM {table} WHERE {column} IN ({placeholders})", tuple(identifiers)).fetchall()
        return {row[column]: row for row in rows}

    @staticmethod
    def _fetch_attribute_relations(connection: sqlite3.Connection, relation_ids: set[str]) -> list[sqlite3.Row]:
        if not relation_ids:
            return []
        placeholders = ",".join("?" for _ in relation_ids)
        return connection.execute(
            f"SELECT * FROM attribute_relations WHERE relation_id IN ({placeholders})",
            tuple(relation_ids),
        ).fetchall()
