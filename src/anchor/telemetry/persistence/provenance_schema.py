"""SQLite schema for Anchor's participant-oriented provenance model."""

from __future__ import annotations

import sqlite3


SCHEMA_VERSION = "4"


def create_schema(connection: sqlite3.Connection, drop_existing: bool = False) -> None:
    """Create the new provenance schema in ``connection``.

    The schema is intentionally non-destructive by default.  Passing
    ``drop_existing=True`` is useful for fresh test databases and local
    experiments where the old database is being discarded.
    """

    if not drop_existing:
        existing_tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        if "workflow_executions" in existing_tables:
            columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(workflow_executions)")
            }
            if "workflow_id" not in columns:
                raise RuntimeError(
                    "The SQLite file uses Anchor's legacy provenance schema. "
                    "Remove it or set ANCHOR_DB_PATH to a new SQLite file; automatic migration is not supported."
                )

    drop_statements = """
        DROP TABLE IF EXISTS attribute_relations;
        DROP TABLE IF EXISTS attribute_values;
        DROP TABLE IF EXISTS attributes;
        DROP TABLE IF EXISTS relations;
        DROP TABLE IF EXISTS interactions;
        DROP TABLE IF EXISTS task_executions;
        DROP TABLE IF EXISTS tasks;
        DROP TABLE IF EXISTS intentions;
        DROP TABLE IF EXISTS capabilities;
        DROP TABLE IF EXISTS participants;
        DROP TABLE IF EXISTS workflow_executions;
        DROP TABLE IF EXISTS workflows;
        DROP TABLE IF EXISTS schema_meta;
    """ if drop_existing else ""

    connection.executescript(
        f"""
        PRAGMA foreign_keys = ON;

        {drop_statements}

        CREATE TABLE IF NOT EXISTS schema_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS workflows (
            workflow_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT
        );

        CREATE TABLE IF NOT EXISTS workflow_executions (
            workflow_exec_id TEXT PRIMARY KEY,
            workflow_id TEXT NOT NULL,
            root_interaction_id TEXT,
            goal TEXT,
            final_output_json TEXT,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            error_message TEXT,
            aggregated_model_metrics_json TEXT,
            telemetry_json TEXT,
            runtime_environment_json TEXT,
            FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id)
        );

        CREATE TABLE IF NOT EXISTS participants (
            participant_id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            supervisor_id TEXT,
            model_config_json TEXT,
            tool_schema_json TEXT,
            FOREIGN KEY (supervisor_id) REFERENCES participants(participant_id)
        );

        CREATE TABLE IF NOT EXISTS capabilities (
            capability_id TEXT PRIMARY KEY,
            owner_participant_id TEXT NOT NULL,
            target_participant_id TEXT NOT NULL,
            type TEXT NOT NULL,
            granted_at TEXT,
            valid_from TEXT,
            valid_until TEXT,
            constraints_json TEXT,
            evidence_json TEXT,
            FOREIGN KEY (owner_participant_id) REFERENCES participants(participant_id),
            FOREIGN KEY (target_participant_id) REFERENCES participants(participant_id)
        );

        CREATE TABLE IF NOT EXISTS intentions (
            intention_id TEXT PRIMARY KEY,
            created_by_participant_id TEXT NOT NULL,
            created_by_interaction_id TEXT,
            goal TEXT,
            reasoning TEXT,
            confidence TEXT NOT NULL,
            evidence_json TEXT,
            timestamp TEXT NOT NULL,
            FOREIGN KEY (created_by_participant_id) REFERENCES participants(participant_id),
            FOREIGN KEY (created_by_interaction_id) REFERENCES interactions(interaction_id)
        );

        CREATE TABLE IF NOT EXISTS relations (
            relation_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT
        );

        CREATE TABLE IF NOT EXISTS attributes (
            attribute_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            data_type TEXT,
            description TEXT
        );

        CREATE TABLE IF NOT EXISTS attribute_values (
            attribute_value_id TEXT PRIMARY KEY,
            attribute_id TEXT NOT NULL,
            value_json TEXT NOT NULL,
            mime_type TEXT,
            source_task_exec_id TEXT,
            FOREIGN KEY (attribute_id) REFERENCES attributes(attribute_id)
        );

        CREATE TABLE IF NOT EXISTS attribute_relations (
            attribute_relation_id TEXT PRIMARY KEY,
            relation_id TEXT NOT NULL,
            attribute_id TEXT NOT NULL,
            attribute_value_id TEXT,
            FOREIGN KEY (relation_id) REFERENCES relations(relation_id),
            FOREIGN KEY (attribute_id) REFERENCES attributes(attribute_id),
            FOREIGN KEY (attribute_value_id) REFERENCES attribute_values(attribute_value_id)
        );

        CREATE TABLE IF NOT EXISTS tasks (
            task_id TEXT PRIMARY KEY,
            workflow_id TEXT,
            name TEXT NOT NULL,
            description TEXT,
            input_relation_id TEXT,
            output_relation_id TEXT,
            FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id),
            FOREIGN KEY (input_relation_id) REFERENCES relations(relation_id),
            FOREIGN KEY (output_relation_id) REFERENCES relations(relation_id)
        );

        CREATE TABLE IF NOT EXISTS task_executions (
            task_exec_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            workflow_exec_id TEXT NOT NULL,
            parent_task_exec_id TEXT,
            created_by_interaction_id TEXT,
            assigned_to_participant_id TEXT,
            status TEXT NOT NULL,
            input_json TEXT,
            output_json TEXT,
            input_relation_id TEXT,
            output_relation_id TEXT,
            started_at TEXT,
            ended_at TEXT,
            telemetry_json TEXT,
            runtime_environment_json TEXT,
            FOREIGN KEY (task_id) REFERENCES tasks(task_id),
            FOREIGN KEY (workflow_exec_id) REFERENCES workflow_executions(workflow_exec_id),
            FOREIGN KEY (parent_task_exec_id) REFERENCES task_executions(task_exec_id),
            FOREIGN KEY (assigned_to_participant_id) REFERENCES participants(participant_id),
            FOREIGN KEY (input_relation_id) REFERENCES relations(relation_id),
            FOREIGN KEY (output_relation_id) REFERENCES relations(relation_id)
        );

        CREATE TABLE IF NOT EXISTS interactions (
            interaction_id TEXT PRIMARY KEY,
            workflow_exec_id TEXT NOT NULL,
            source_participant_id TEXT NOT NULL,
            target_participant_id TEXT,
            type TEXT NOT NULL,
            related_task_exec_id TEXT,
            based_on_intention_id TEXT,
            caused_by_interaction_id TEXT,
            payload_json TEXT,
            timestamp TEXT NOT NULL,
            FOREIGN KEY (workflow_exec_id) REFERENCES workflow_executions(workflow_exec_id),
            FOREIGN KEY (source_participant_id) REFERENCES participants(participant_id),
            FOREIGN KEY (target_participant_id) REFERENCES participants(participant_id),
            FOREIGN KEY (related_task_exec_id) REFERENCES task_executions(task_exec_id),
            FOREIGN KEY (based_on_intention_id) REFERENCES intentions(intention_id),
            FOREIGN KEY (caused_by_interaction_id) REFERENCES interactions(interaction_id)
        );

        CREATE INDEX IF NOT EXISTS idx_workflow_executions_workflow_id
            ON workflow_executions(workflow_id);
        CREATE INDEX IF NOT EXISTS idx_participants_supervisor_id
            ON participants(supervisor_id);
        CREATE INDEX IF NOT EXISTS idx_capabilities_owner_participant_id
            ON capabilities(owner_participant_id);
        CREATE INDEX IF NOT EXISTS idx_capabilities_target_participant_id
            ON capabilities(target_participant_id);
        CREATE INDEX IF NOT EXISTS idx_tasks_workflow_id
            ON tasks(workflow_id);
        CREATE INDEX IF NOT EXISTS idx_task_executions_workflow_exec_id
            ON task_executions(workflow_exec_id);
        CREATE INDEX IF NOT EXISTS idx_task_executions_parent_task_exec_id
            ON task_executions(parent_task_exec_id);
        CREATE INDEX IF NOT EXISTS idx_interactions_workflow_exec_id
            ON interactions(workflow_exec_id);
        CREATE INDEX IF NOT EXISTS idx_interactions_related_task_exec_id
            ON interactions(related_task_exec_id);
        CREATE INDEX IF NOT EXISTS idx_attribute_relations_relation_id
            ON attribute_relations(relation_id);

        INSERT INTO schema_meta(key, value)
        VALUES ('schema_version', '{SCHEMA_VERSION}')
        ON CONFLICT(key) DO UPDATE SET value = excluded.value;
        """
    )

    # The telemetry column was added after the first provenance databases were
    # generated.  Keep this additive check so a local database can be reused;
    # fresh databases already include the column above.
    workflow_columns = {
        row[1]
        for row in connection.execute("PRAGMA table_info(workflow_executions)")
    }
    if "telemetry_json" not in workflow_columns:
        connection.execute("ALTER TABLE workflow_executions ADD COLUMN telemetry_json TEXT")
    intention_columns = {
        row[1]
        for row in connection.execute("PRAGMA table_info(intentions)")
    }
    if "created_by_interaction_id" not in intention_columns:
        connection.execute(
            "ALTER TABLE intentions ADD COLUMN created_by_interaction_id TEXT"
        )
    connection.execute(
        "UPDATE schema_meta SET value = ? WHERE key = 'schema_version'",
        (SCHEMA_VERSION,),
    )
    connection.commit()
