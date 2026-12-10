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


def default_query_directory() -> Path | None:
    """Return the configured query pack, when one is available.

    The visualizer remains use-case agnostic.  A query pack is an optional
    directory containing a ``manifest.json`` and read-only SQL files.  The
    environment variable is useful for installed applications, while the
    repository-local AQ-Health pack makes the examples work out of the box
    from a checkout.
    """

    configured = os.getenv("ANCHOR_QUERY_DIR")
    if configured:
        return Path(configured).expanduser()
    repository_root = Path(__file__).resolve().parents[3]
    candidate = repository_root / "examples" / "commons" / "aq_health_etl" / "queries"
    return candidate if candidate.exists() else None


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

    @staticmethod
    def _query_directory(query_directory: str | Path | None = None) -> Path | None:
        directory = Path(query_directory).expanduser() if query_directory else default_query_directory()
        if directory is None:
            return None
        return directory

    @staticmethod
    def _normalize_query_scope(raw_scope: Any) -> dict[str, Any]:
        """Normalize legacy and structured query-scope declarations."""

        if isinstance(raw_scope, dict):
            default = str(raw_scope.get("default", "execution"))
            allowed = raw_scope.get("allowed", [default])
        elif raw_scope == "workflow-or-experiment":
            default, allowed = "workflow", ["execution", "workflow", "database"]
        elif raw_scope == "workflow":
            # Older manifests used ``workflow`` for a query that could be
            # drilled down to one execution. Keep that behavior available
            # while new manifests can state the default unambiguously.
            default, allowed = "execution", ["execution", "workflow", "database"]
        else:
            default, allowed = "execution", ["execution", "workflow", "database"]
        if not isinstance(allowed, list):
            allowed = [default]
        allowed = [str(value) for value in allowed if str(value) in {"execution", "workflow", "database"}]
        if default not in allowed:
            allowed.insert(0, default)
        return {"default": default, "allowed": list(dict.fromkeys(allowed))}

    def query_catalog(self, query_directory: str | Path | None = None) -> dict[str, Any]:
        """Load a use-case query manifest without exposing filesystem paths."""

        directory = self._query_directory(query_directory)
        if directory is None:
            return {"name": None, "version": None, "read_only": True, "queries": []}
        manifest_path = directory / "manifest.json"
        if not manifest_path.exists():
            return {"name": directory.name, "version": None, "read_only": True, "queries": []}
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Unable to read query manifest: {manifest_path}") from exc
        queries = manifest.get("queries", [])
        if not isinstance(queries, list):
            raise RuntimeError("Query manifest must contain a list under 'queries'.")
        public_queries: list[dict[str, Any]] = []
        for entry in queries:
            if not isinstance(entry, dict) or not entry.get("id") or not entry.get("file"):
                continue
            public_entry = {
                key: entry[key]
                for key in ("id", "file", "title", "description", "parameters")
                if key in entry
            }
            public_entry["scope"] = self._normalize_query_scope(entry.get("scope"))
            public_queries.append(public_entry)
        return {
            "name": manifest.get("name", directory.name),
            "version": manifest.get("version"),
            "read_only": bool(manifest.get("read_only", True)),
            "default_row_limit": int(manifest.get("default_row_limit", 1000)),
            "queries": public_queries,
        }

    def workflow_profile(
        self,
        workflow_exec_id: str,
        query_directory: str | Path | None = None,
    ) -> dict[str, Any]:
        """Return optional custom metadata for the selected workflow.

        A query pack may provide ``workflow_metadata.json``.  Profiles can be
        selected by execution id, workflow id, or workflow name, and a
        ``default`` profile is used as a fallback.  Without that file, the
        profile is generated from the workflow row so the UI still has a
        useful context panel.
        """

        workflow = next(
            (item for item in self.workflows() if item.get("workflow_exec_id") == workflow_exec_id),
            None,
        )
        if workflow is None:
            raise KeyError(f"Workflow execution not found: {workflow_exec_id}")
        directory = self._query_directory(query_directory)
        metadata: dict[str, Any] = {}
        if directory is not None:
            metadata_path = directory / "workflow_metadata.json"
            if metadata_path.exists():
                try:
                    loaded = json.loads(metadata_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise RuntimeError(f"Unable to read workflow metadata: {metadata_path}") from exc
                if not isinstance(loaded, dict):
                    raise RuntimeError("Workflow metadata must be a JSON object.")
                metadata = loaded

        profiles = metadata.get("workflows", {})
        if isinstance(profiles, dict):
            profile = (
                profiles.get(workflow_exec_id)
                or profiles.get(workflow.get("workflow_id"))
                or profiles.get(workflow.get("workflow_name"))
                or metadata.get("default", {})
            )
        else:
            profile = metadata.get("default", metadata)
        if not isinstance(profile, dict):
            profile = {}

        catalog = self.query_catalog(directory)
        result = {
            "workflow_exec_id": workflow_exec_id,
            "workflow_id": workflow.get("workflow_id"),
            "workflow_name": workflow.get("workflow_name"),
            "status": workflow.get("status"),
            "goal": workflow.get("goal"),
            "title": profile.get("title") or workflow.get("workflow_name") or f"Run {workflow_exec_id[:8]}",
            "description": profile.get("description") or workflow.get("workflow_description") or workflow.get("goal"),
            "query_ids": profile.get("query_ids") or [entry["id"] for entry in catalog["queries"]],
            "highlights": profile.get("highlights", []),
            "links": profile.get("links", {}),
            "notes": profile.get("notes", []),
        }
        return result

    def _resolve_query_scope(
        self,
        entry: dict[str, Any],
        parameters: dict[str, Any],
        requested_scope: str | None,
        selected_workflow_exec_id: str | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        scope_info = self._normalize_query_scope(entry.get("scope"))
        scope = requested_scope or scope_info["default"]
        if scope not in scope_info["allowed"]:
            allowed = ", ".join(scope_info["allowed"])
            raise ValueError(f"Query {entry['id']} does not support scope '{scope}'. Allowed: {allowed}.")

        bind = dict(parameters)
        workflow = None
        if selected_workflow_exec_id:
            workflow = next(
                (
                    item
                    for item in self.workflows()
                    if item.get("workflow_exec_id") == selected_workflow_exec_id
                ),
                None,
            )
            if workflow is None:
                raise KeyError(f"Workflow execution not found: {selected_workflow_exec_id}")

        if scope == "execution":
            if workflow is None:
                raise ValueError("An execution must be selected for this query scope.")
            bind["workflow_exec_id"] = selected_workflow_exec_id
            bind["workflow_id"] = workflow.get("workflow_id")
        elif scope == "workflow":
            if workflow is None:
                raise ValueError("A workflow execution must be selected to identify the workflow scope.")
            bind["workflow_exec_id"] = None
            bind["workflow_id"] = workflow.get("workflow_id")
        else:
            bind["workflow_exec_id"] = None
            bind["workflow_id"] = None

        return bind, {
            "type": scope,
            "workflow_exec_id": bind.get("workflow_exec_id"),
            "workflow_id": bind.get("workflow_id"),
        }

    @staticmethod
    def _validate_read_only_sql(sql: str) -> None:
        """Reject accidental multi-statement or mutating query files."""

        statement = sql.lstrip()
        while statement.startswith("--"):
            newline = statement.find("\n")
            if newline < 0:
                statement = ""
                break
            statement = statement[newline + 1 :].lstrip()
        if not statement.upper().startswith(("SELECT", "WITH", "EXPLAIN")):
            raise RuntimeError("Provenance queries must start with SELECT, WITH, or EXPLAIN.")
        if ";" in statement.rstrip().rstrip(";"):
            raise RuntimeError("Provenance query files may contain only one SQL statement.")

    def run_query(
        self,
        query_id: str,
        parameters: dict[str, Any] | None = None,
        query_directory: str | Path | None = None,
        row_limit: int | None = None,
        scope: str | None = None,
        selected_workflow_exec_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute one registered read-only query and return tabular JSON."""

        directory = self._query_directory(query_directory)
        catalog = self.query_catalog(directory)
        entry = next((item for item in catalog["queries"] if item.get("id") == query_id), None)
        if entry is None:
            raise KeyError(f"Unknown provenance query: {query_id}")
        sql_path = directory / str(entry["file"]) if directory is not None else None
        if sql_path is None or not sql_path.exists():
            raise FileNotFoundError(f"SQL file for query {query_id} was not found.")
        try:
            sql = sql_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise RuntimeError(f"Unable to read SQL query: {sql_path}") from exc
        self._validate_read_only_sql(sql)

        parameter_values = parameters or {}
        scope_payload = {"type": "custom"}
        if scope is not None or selected_workflow_exec_id is not None:
            parameter_values, scope_payload = self._resolve_query_scope(
                entry,
                parameter_values,
                scope,
                selected_workflow_exec_id,
            )
        declared_parameters = entry.get("parameters", [])
        bind: dict[str, Any] = {}
        for parameter in declared_parameters:
            if not isinstance(parameter, dict) or not parameter.get("name"):
                continue
            name = str(parameter["name"])
            if name in parameter_values:
                bind[name] = parameter_values[name]
            elif parameter.get("required"):
                raise ValueError(f"Missing required query parameter: {name}")
            else:
                bind[name] = parameter.get("default")

        try:
            limit = int(row_limit or catalog.get("default_row_limit", 1000))
        except (TypeError, ValueError) as exc:
            raise ValueError("row_limit must be an integer.") from exc
        limit = max(1, min(limit, 5000))
        with self._connect() as connection:
            try:
                cursor = connection.execute(sql, bind)
                columns = [description[0] for description in cursor.description or []]
                raw_rows = cursor.fetchmany(limit + 1)
            except sqlite3.Error as exc:
                raise ValueError(f"Query {query_id} could not be executed: {exc}") from exc
        truncated = len(raw_rows) > limit
        rows = [dict(zip(columns, row)) for row in raw_rows[:limit]]
        return {
            "query": entry,
            "parameters": bind,
            "scope": scope_payload,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
        }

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
