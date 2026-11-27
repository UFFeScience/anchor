from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any


def default_database_path() -> Path:
    return Path(os.getenv("ANCHOR_OUTPUT_PATH", ".anchor")) / "workflow_db.sqlite"


def available_database_paths(root: str | Path | None = None) -> list[Path]:
    base = Path(root or os.getenv("ANCHOR_OUTPUT_PATH", ".anchor")).expanduser()
    if not base.exists():
        return []
    return sorted(base.rglob("workflow_db.sqlite"))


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
    return {
        "data": {
            "id": f"{kind}:{identifier}",
            "kind": kind,
            **data,
            "label": label,
        }
    }


def _edge(kind: str, source: str, target: str, label: str | None = None, **data: Any) -> dict[str, Any]:
    edge = {
        "data": {
            "id": f"{kind}:{source}:{target}",
            "kind": kind,
            "source": source,
            "target": target,
        }
    }
    if label:
        edge["data"]["label"] = label
    edge["data"].update(data)
    return edge


def _short_label(value: Any, limit: int = 72) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return f"{text[: limit - 1].rstrip()}…"


_INTERACTION_LABELS = {
    "model_invocation": "LLM",
    "tool_invocation": "Tool",
    "delegation": "Handoff",
    "message": "Message",
    "reflection": "Reflection",
    "observation": "Observation",
    "negotiation": "Negotiation",
}


class ProvenanceRepository:
    """Small read-only SQLite adapter used by the visual explorer."""

    def __init__(self, database_path: str | Path | None = None) -> None:
        self.database_path = Path(database_path or default_database_path()).expanduser()

    def _connect(self) -> sqlite3.Connection:
        if not self.database_path.exists():
            candidates = available_database_paths(self.database_path.parent)
            hint = ""
            if candidates:
                hint = " Available databases: " + ", ".join(str(path) for path in candidates[:8])
            raise FileNotFoundError(
                f"SQLite provenance database not found: {self.database_path}.{hint}"
            )
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 2000")
        return connection

    def workflows(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT workflow_exec_id, workflow_def_id, goal, status,
                       started_at, ended_at, error_message,
                       aggregated_model_metrics_json
                FROM workflow_executions
                ORDER BY started_at DESC
                """
            ).fetchall()
        result = []
        for row in rows:
            item = _row(row)
            item["aggregated_model_metrics"] = _json_value(item.pop("aggregated_model_metrics_json"))
            result.append(item)
        return result

    def graph(self, workflow_exec_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            workflow = connection.execute(
                "SELECT * FROM workflow_executions WHERE workflow_exec_id = ?",
                (workflow_exec_id,),
            ).fetchone()
            if workflow is None:
                raise KeyError(f"Workflow execution not found: {workflow_exec_id}")

            tasks = connection.execute(
                "SELECT * FROM task_executions WHERE workflow_exec_id = ? ORDER BY started_at",
                (workflow_exec_id,),
            ).fetchall()
            interactions = connection.execute(
                "SELECT * FROM interactions WHERE workflow_exec_id = ? ORDER BY timestamp",
                (workflow_exec_id,),
            ).fetchall()

            entity_ids = {
                value
                for row in [*tasks, *interactions]
                for value in (
                    row["created_by_entity_id"] if "created_by_entity_id" in row.keys() else None,
                    row["assigned_to_entity_id"] if "assigned_to_entity_id" in row.keys() else None,
                    row["source_entity_id"] if "source_entity_id" in row.keys() else None,
                    row["target_entity_id"] if "target_entity_id" in row.keys() else None,
                )
                if value
            }

            # Include supervisors so the agent hierarchy remains navigable.
            entities_by_id: dict[str, sqlite3.Row] = {}
            pending = list(entity_ids)
            while pending:
                entity_id = pending.pop()
                if entity_id in entities_by_id:
                    continue
                entity = connection.execute(
                    "SELECT * FROM entities WHERE entity_id = ?", (entity_id,)
                ).fetchone()
                if entity is None:
                    continue
                entities_by_id[entity_id] = entity
                if entity["supervisor_id"]:
                    pending.append(entity["supervisor_id"])

            interaction_ids = {row["interaction_id"] for row in interactions}
            intention_ids = {
                row["based_on_intention_id"]
                for row in interactions
                if row["based_on_intention_id"]
            }
            intentions = []
            if intention_ids:
                placeholders = ",".join("?" for _ in intention_ids)
                intentions = connection.execute(
                    f"SELECT * FROM intentions WHERE intention_id IN ({placeholders})",
                    tuple(intention_ids),
                ).fetchall()

        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        workflow_data = _row(workflow)
        workflow_data["final_output"] = _json_value(workflow_data.pop("final_output_json"))
        workflow_data["aggregated_model_metrics"] = _json_value(
            workflow_data.pop("aggregated_model_metrics_json")
        )
        nodes.append(_node("workflow", workflow_exec_id, f"Run {workflow_exec_id[:8]}", **workflow_data))

        entity_names = {entity["entity_id"]: entity["name"] for entity in entities_by_id.values()}
        top_level_agents = [
            entity
            for entity in entities_by_id.values()
            if entity["type"] == "agent" and not entity["supervisor_id"]
        ]
        for agent in top_level_agents:
            edges.append(
                _edge(
                    "workflow_agent",
                    f"workflow:{workflow_exec_id}",
                    f"entity:{agent['entity_id']}",
                    "agent",
                )
            )

        for row in entities_by_id.values():
            data = _row(row)
            data["model_config"] = _json_value(data.pop("model_config_json"))
            data["tool_schema"] = _json_value(data.pop("tool_schema_json"))
            nodes.append(_node("entity", data["entity_id"], data["name"], **data))
            if data.get("supervisor_id"):
                edges.append(
                    _edge(
                        "supervisor",
                        f"entity:{data['supervisor_id']}",
                        f"entity:{data['entity_id']}",
                        "supervises",
                    )
                )

        for row in tasks:
            data = _row(row)
            data["input"] = _json_value(data.pop("input_json"))
            data["output"] = _json_value(data.pop("output_json"))
            data["metrics"] = _json_value(data.pop("metrics_json"))
            label = entity_names.get(data.get("assigned_to_entity_id")) or f"Task {data['task_exec_id'][:8]}"
            data["label_detail"] = _short_label(data.get("input"), 120)
            nodes.append(_node("task", data["task_exec_id"], label, **data))
            if data.get("parent_task_exec_id"):
                edges.append(
                    _edge(
                        "parent_task",
                        f"task:{data['parent_task_exec_id']}",
                        f"task:{data['task_exec_id']}",
                        "child task",
                    )
                )
            if data.get("created_by_entity_id"):
                edges.append(
                    _edge(
                        "created_by",
                        f"entity:{data['created_by_entity_id']}",
                        f"task:{data['task_exec_id']}",
                    )
                )
            if data.get("assigned_to_entity_id"):
                edges.append(
                    _edge(
                        "assigned_to",
                        f"task:{data['task_exec_id']}",
                        f"entity:{data['assigned_to_entity_id']}",
                    )
                )

        for row in intentions:
            data = _row(row)
            data["evidence"] = _json_value(data.pop("evidence_json"))
            nodes.append(_node("intention", data["intention_id"], data.get("goal") or "Intention", **data))
            if data.get("created_by_entity_id"):
                edges.append(
                    _edge(
                        "created_by",
                        f"entity:{data['created_by_entity_id']}",
                        f"intention:{data['intention_id']}",
                    )
                )

        for row in interactions:
            data = _row(row)
            data["payload"] = _json_value(data.pop("payload_json"))
            nodes.append(
                _node(
                    "interaction",
                    data["interaction_id"],
                    _INTERACTION_LABELS.get(data.get("type"), data.get("type") or "Interaction"),
                    **data,
                )
            )
            if data.get("source_entity_id") and data.get("target_entity_id"):
                edges.append(
                    _edge(
                        "interaction_target",
                        f"entity:{data['source_entity_id']}",
                        f"entity:{data['target_entity_id']}",
                        str(data.get("type") or "interaction"),
                        interaction_id=data["interaction_id"],
                    )
                )
            if data.get("related_task_exec_id"):
                edges.append(
                    _edge(
                        "related_task",
                        f"interaction:{data['interaction_id']}",
                        f"task:{data['related_task_exec_id']}",
                    )
                )
            if data.get("caused_by_interaction_id") in interaction_ids:
                edges.append(
                    _edge(
                        "caused_by",
                        f"interaction:{data['caused_by_interaction_id']}",
                        f"interaction:{data['interaction_id']}",
                    )
                )
            if data.get("based_on_intention_id"):
                edges.append(
                    _edge(
                        "based_on",
                        f"intention:{data['based_on_intention_id']}",
                        f"interaction:{data['interaction_id']}",
                    )
                )

        if workflow_data.get("root_interaction_id"):
            edges.append(
                _edge(
                    "root",
                    f"workflow:{workflow_exec_id}",
                    f"interaction:{workflow_data['root_interaction_id']}",
                    "root interaction",
                )
            )

        return {
            "workflow": workflow_data,
            "nodes": nodes,
            "edges": edges,
            "counts": {
                "nodes": len(nodes),
                "edges": len(edges),
                "entities": len(entities_by_id),
                "tasks": len(tasks),
                "interactions": len(interactions),
                "intentions": len(intentions),
            },
        }
