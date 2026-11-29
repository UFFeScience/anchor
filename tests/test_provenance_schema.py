import sqlite3
import unittest

from anchor.telemetry.persistence.provenance_schema import create_schema


class ProvenanceSchemaTests(unittest.TestCase):
    def test_new_schema_contains_model_tables_and_version(self) -> None:
        connection = sqlite3.connect(":memory:")
        create_schema(connection, drop_existing=True)

        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        self.assertTrue(
            {
                "schema_meta",
                "workflows",
                "workflow_executions",
                "participants",
                "capabilities",
                "intentions",
                "tasks",
                "task_executions",
                "interactions",
                "relations",
                "attributes",
                "attribute_values",
                "attribute_relations",
            }.issubset(tables)
        )

        version = connection.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()[0]
        self.assertEqual(version, "4")
        intention_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(intentions)")
        }
        self.assertIn("created_by_interaction_id", intention_columns)

    def test_schema_is_non_destructive_by_default(self) -> None:
        connection = sqlite3.connect(":memory:")
        create_schema(connection, drop_existing=True)
        connection.execute(
            "INSERT INTO workflows(workflow_id, name) VALUES (?, ?)",
            ("workflow-1", "example"),
        )
        connection.commit()

        create_schema(connection)

        row = connection.execute(
            "SELECT name FROM workflows WHERE workflow_id = ?", ("workflow-1",)
        ).fetchone()
        self.assertEqual(row[0], "example")

    def test_legacy_schema_fails_with_actionable_message(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.execute("CREATE TABLE workflow_executions (workflow_exec_id TEXT PRIMARY KEY)")

        with self.assertRaisesRegex(RuntimeError, "legacy provenance schema"):
            create_schema(connection)


if __name__ == "__main__":
    unittest.main()
