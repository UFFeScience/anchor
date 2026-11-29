"""Persistence writer for the participant-oriented provenance schema."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Iterable
from uuid import UUID

from pydantic import BaseModel

from anchor.telemetry.persistence.provenance_schema import create_schema
from anchor.telemetry.translator import TraceSemanticBundle


def _default_db_path() -> Path:
    configured = os.getenv("ANCHOR_DB_PATH")
    if configured:
        return Path(configured)
    return Path(os.getenv("ANCHOR_OUTPUT_PATH", ".anchor")) / "workflow_db.sqlite"


DEFAULT_DB_PATH = _default_db_path()


def _json_default(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"Unsupported JSON value: {type(value)!r}")


def _json(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", by_alias=True)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=_json_default)


def _model_dict(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json", by_alias=True)


class TracePersistence:
    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        create_schema(connection, drop_existing=False)
        return connection

    @staticmethod
    def _upsert(
        connection: sqlite3.Connection,
        table: str,
        key: str,
        values: dict[str, Any],
    ) -> None:
        columns = tuple(values)
        placeholders = ", ".join("?" for _ in columns)
        assignments = ", ".join(
            f"{column} = excluded.{column}" for column in columns if column != key
        )
        sql = (
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders}) "
            f"ON CONFLICT({key}) DO UPDATE SET {assignments}"
        )
        connection.execute(sql, tuple(values[column] for column in columns))

    def persist(self, bundle: TraceSemanticBundle) -> None:
        with self._connect() as connection:
            self._upsert(
                connection,
                "workflows",
                "workflow_id",
                _model_dict(bundle.workflow),
            )
            self._upsert(
                connection,
                "workflow_executions",
                "workflow_exec_id",
                self._workflow_execution_row(bundle.workflow_execution),
            )

            for participant in bundle.participants:
                self._upsert(
                    connection,
                    "participants",
                    "participant_id",
                    self._participant_row(participant),
                )
            for capability in bundle.capabilities:
                self._upsert(
                    connection,
                    "capabilities",
                    "capability_id",
                    self._capability_row(capability),
                )
            for intention in bundle.intentions:
                self._upsert(
                    connection,
                    "intentions",
                    "intention_id",
                    self._intention_row(intention),
                )
            for relation in bundle.relations:
                self._upsert(connection, "relations", "relation_id", _model_dict(relation))
            for attribute in bundle.attributes:
                self._upsert(connection, "attributes", "attribute_id", _model_dict(attribute))
            for value in bundle.attribute_values:
                self._upsert(
                    connection,
                    "attribute_values",
                    "attribute_value_id",
                    self._attribute_value_row(value),
                )
            for association in bundle.attribute_relations:
                self._upsert(
                    connection,
                    "attribute_relations",
                    "attribute_relation_id",
                    _model_dict(association),
                )
            for task in bundle.tasks:
                self._upsert(connection, "tasks", "task_id", _model_dict(task))
            for execution in bundle.task_executions:
                self._upsert(
                    connection,
                    "task_executions",
                    "task_exec_id",
                    self._task_execution_row(execution),
                )

            for interaction in self._causal_order(bundle.interactions):
                self._upsert(
                    connection,
                    "interactions",
                    "interaction_id",
                    self._interaction_row(interaction),
                )
            connection.commit()

    @staticmethod
    def _workflow_execution_row(model: BaseModel) -> dict[str, Any]:
        data = _model_dict(model)
        return {
            "workflow_exec_id": data["workflow_exec_id"],
            "workflow_id": data["workflow_id"],
            "root_interaction_id": data.get("root_interaction_id"),
            "goal": data.get("goal"),
            "final_output_json": _json(data.get("final_output")),
            "status": data["status"],
            "started_at": data["started_at"],
            "ended_at": data.get("ended_at"),
            "error_message": data.get("error_message"),
            "aggregated_model_metrics_json": _json(data.get("aggregated_model_metrics")),
            "telemetry_json": _json(data.get("telemetry")),
            "runtime_environment_json": _json(data.get("runtime_environment")),
        }

    @staticmethod
    def _participant_row(model: BaseModel) -> dict[str, Any]:
        data = _model_dict(model)
        return {
            "participant_id": data["participant_id"],
            "type": data["type"],
            "name": data["name"],
            "description": data.get("description"),
            "supervisor_id": data.get("supervisor_id"),
            "model_config_json": _json(data.get("model_config")),
            "tool_schema_json": _json(data.get("tool_schema")),
        }

    @staticmethod
    def _capability_row(model: BaseModel) -> dict[str, Any]:
        data = _model_dict(model)
        return {
            "capability_id": data["capability_id"],
            "owner_participant_id": data["owner_participant_id"],
            "target_participant_id": data["target_participant_id"],
            "type": data["type"],
            "granted_at": data.get("granted_at"),
            "valid_from": data.get("valid_from"),
            "valid_until": data.get("valid_until"),
            "constraints_json": _json(data.get("constraints")),
            "evidence_json": _json(data.get("evidence")),
        }

    @staticmethod
    def _intention_row(model: BaseModel) -> dict[str, Any]:
        data = _model_dict(model)
        return {
            "intention_id": data["intention_id"],
            "created_by_participant_id": data["created_by_participant_id"],
            "goal": data.get("goal"),
            "reasoning": data.get("reasoning"),
            "confidence": data["confidence"],
            "evidence_json": _json(data.get("evidence")),
            "timestamp": data["timestamp"],
        }

    @staticmethod
    def _attribute_value_row(model: BaseModel) -> dict[str, Any]:
        data = _model_dict(model)
        return {
            "attribute_value_id": data["attribute_value_id"],
            "attribute_id": data["attribute_id"],
            "value_json": _json(data.get("value")) or "null",
            "mime_type": data.get("mime_type"),
            "source_task_exec_id": data.get("source_task_exec_id"),
        }

    @staticmethod
    def _task_execution_row(model: BaseModel) -> dict[str, Any]:
        data = _model_dict(model)
        return {
            "task_exec_id": data["task_exec_id"],
            "task_id": data["task_id"],
            "workflow_exec_id": data["workflow_exec_id"],
            "parent_task_exec_id": data.get("parent_task_exec_id"),
            "created_by_interaction_id": data.get("created_by_interaction_id"),
            "assigned_to_participant_id": data.get("assigned_to_participant_id"),
            "status": data["status"],
            "input_json": _json(data.get("input")),
            "output_json": _json(data.get("output")),
            "input_relation_id": data.get("input_relation_id"),
            "output_relation_id": data.get("output_relation_id"),
            "started_at": data.get("started_at"),
            "ended_at": data.get("ended_at"),
            "telemetry_json": _json(data.get("telemetry")),
            "runtime_environment_json": _json(data.get("runtime_environment")),
        }

    @staticmethod
    def _interaction_row(model: BaseModel) -> dict[str, Any]:
        data = _model_dict(model)
        return {
            "interaction_id": data["interaction_id"],
            "workflow_exec_id": data["workflow_exec_id"],
            "source_participant_id": data["source_participant_id"],
            "target_participant_id": data.get("target_participant_id"),
            "type": data["type"],
            "related_task_exec_id": data.get("related_task_exec_id"),
            "based_on_intention_id": data.get("based_on_intention_id"),
            "caused_by_interaction_id": data.get("caused_by_interaction_id"),
            "payload_json": _json(data.get("payload")),
            "timestamp": data["timestamp"],
        }

    @staticmethod
    def _causal_order(interactions: Iterable[BaseModel]) -> list[BaseModel]:
        by_id = {interaction.interaction_id: interaction for interaction in interactions}
        ordered: list[BaseModel] = []
        visited: set[UUID] = set()

        def visit(interaction: BaseModel) -> None:
            if interaction.interaction_id in visited:
                return
            cause_id = interaction.caused_by_interaction_id
            if cause_id in by_id:
                visit(by_id[cause_id])
            visited.add(interaction.interaction_id)
            ordered.append(interaction)

        for interaction in interactions:
            visit(interaction)
        return ordered


__all__ = ["DEFAULT_DB_PATH", "TracePersistence"]
