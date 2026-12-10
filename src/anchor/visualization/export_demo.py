"""Export a privacy-audited, static Provenance Explorer demo.

The generated bundle contains only JSON fixtures and the read-only explorer
assets.  It deliberately does not copy the SQLite database, SQL files,
artifacts, diagnostics, logs, input data, or ground truth.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import quote

from anchor.visualization.repository import ProvenanceRepository


_LOCAL_PATH_RE = re.compile(
    r"(?:/(?:Users|home|private/var|var/folders|tmp|private/tmp)/[^\s\"'<>\],}]+|[A-Za-z]:\\\\Users\\[^\s\"'<>\],}]+)"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_RE = re.compile(r"\b(?:gsk_|sk-|xoxb-|xoxp-)[A-Za-z0-9_-]{8,}\b")
_SENSITIVE_KEY_PARTS = (
    "api_key",
    "access_token",
    "refresh_token",
    "authorization",
    "password",
    "client_secret",
    "private_key",
)
_MACHINE_KEYS = {
    "hostname",
    "host_name",
    "node_name",
    "pod_name",
    "cluster_name",
    "username",
    "user_name",
    "home_dir",
    "cwd",
    "working_directory",
}


def sanitize(value: Any, key: str | None = None) -> Any:
    """Remove local paths, credentials, contact data, and machine identity."""

    normalized_key = key.lower() if key else ""
    if any(part in normalized_key for part in _SENSITIVE_KEY_PARTS):
        return "[redacted]"
    if normalized_key in _MACHINE_KEYS:
        return "demo-node"
    if isinstance(value, dict):
        return {str(item_key): sanitize(item_value, str(item_key)) for item_key, item_value in value.items()}
    if isinstance(value, list):
        return [sanitize(item, key) for item in value]
    if isinstance(value, tuple):
        return [sanitize(item, key) for item in value]
    if isinstance(value, Path):
        return "<local-path>"
    if isinstance(value, str):
        result = _SECRET_RE.sub("[redacted-secret]", value)
        result = _EMAIL_RE.sub("[redacted-email]", result)
        return _LOCAL_PATH_RE.sub("<local-path>", result)
    return value


def _public_workflow(workflow: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "workflow_exec_id",
        "workflow_id",
        "workflow_name",
        "workflow_description",
        "status",
        "started_at",
        "ended_at",
        "label",
        "goal",
    )
    return sanitize({field: workflow.get(field) for field in fields})


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _copy_ui(output: Path) -> None:
    static = Path(__file__).with_name("static")
    index = (static / "index.html").read_text(encoding="utf-8")
    index = re.sub(r'href="/static/theme\.css\?[^\"]+"', 'href="theme.css?v=demo1"', index)
    index = index.replace('src="/static/anchor.png"', 'src="anchor.png"')
    index = re.sub(
        r'<script src="/static/app\.js\?[^\"]+"></script>',
        '<script>window.ANCHOR_STATIC_DEMO = true; window.ANCHOR_STATIC_DATA_ROOT = "./data";</script>\n'
        '<script src="app.js?v=demo1"></script>',
        index,
    )
    (output / "index.html").write_text(index, encoding="utf-8")
    shutil.copy2(static / "app.js", output / "app.js")
    shutil.copy2(static / "theme.css", output / "theme.css")
    shutil.copy2(static / "anchor.png", output / "anchor.png")


def _audit_bundle(output: Path) -> None:
    forbidden = (
        re.compile(r"/(?:Users|home)/"),
        re.compile(r"\b(?:gsk_|sk-|xoxb-|xoxp-)[A-Za-z0-9_-]{8,}\b"),
        _EMAIL_RE,
    )
    for path in output.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in {".json", ".html", ".js", ".css", ".md"}:
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in forbidden:
            if pattern.search(text):
                raise RuntimeError(f"Privacy audit failed for generated file: {path}")


def export_demo(
    database_path: str | Path,
    query_directory: str | Path,
    output_directory: str | Path = "demo",
    workflow_exec_id: str | None = None,
    force: bool = False,
) -> Path:
    """Export one selected execution as a static demo bundle."""

    output = Path(output_directory).expanduser()
    if output.exists() and any(output.iterdir()):
        if not force:
            raise FileExistsError(f"Output directory is not empty: {output}. Use --force to replace it.")
        shutil.rmtree(output)
    output.mkdir(parents=True, exist_ok=True)

    repository = ProvenanceRepository(database_path)
    workflows = repository.workflows()
    if not workflows:
        raise RuntimeError("The selected database has no workflow executions.")
    selected = next(
        (item for item in workflows if item.get("workflow_exec_id") == workflow_exec_id),
        None,
    ) if workflow_exec_id else workflows[0]
    if selected is None:
        raise KeyError(f"Workflow execution not found: {workflow_exec_id}")
    selected_id = str(selected["workflow_exec_id"])

    graph = repository.graph(selected_id)
    profile = repository.workflow_profile(selected_id, query_directory)
    catalog = repository.query_catalog(query_directory)
    query_results: dict[str, dict[str, Any]] = {}
    for query in catalog.get("queries", []):
        query_id = str(query["id"])
        query_results[query_id] = {}
        scope = query.get("scope", {})
        allowed_scopes = scope.get("allowed", [scope.get("default", "execution")])
        for query_scope in allowed_scopes:
            try:
                result = repository.run_query(
                    query_id,
                    query_directory=query_directory,
                    scope=query_scope,
                    selected_workflow_exec_id=selected_id,
                )
            except (KeyError, RuntimeError, ValueError):
                # A static demo should still export if an optional query has no
                # rows for the selected snapshot.  The empty result is explicit.
                result = {
                    "query": query,
                    "parameters": {},
                    "scope": {"type": query_scope},
                    "columns": [],
                    "rows": [],
                    "row_count": 0,
                    "truncated": False,
                }
            query_results[query_id][query_scope] = sanitize(result)

    _copy_ui(output)
    _write_json(output / "data" / "workflows.json", {"workflows": [_public_workflow(selected)]})
    _write_json(output / "data" / "graphs" / f"{quote(selected_id, safe='')}.json", sanitize(graph))
    _write_json(output / "data" / "profiles" / f"{quote(selected_id, safe='')}.json", sanitize(profile))
    _write_json(output / "data" / "query-catalog.json", sanitize(catalog))
    _write_json(output / "data" / "query-results.json", query_results)
    _write_json(
        output / "data" / "manifest.json",
        {
            "schema_version": 1,
            "title": "Anchor Provenance Explorer demo",
            "workflow_exec_id": selected_id,
            "privacy": {
                "sqlite_included": False,
                "input_data_included": False,
                "artifacts_included": False,
                "diagnostics_included": False,
                "ground_truth_included": False,
                "values_sanitized": True,
            },
        },
    )
    (output / "README.md").write_text(
        """# Anchor Provenance Explorer demo

This is a static, read-only snapshot of one AQ-Health ETL execution.
It contains sanitized JSON fixtures and the explorer assets only. The
SQLite database, input data, artifacts, diagnostics, logs, credentials,
and evaluation ground truth are intentionally not included.

Serve this directory over HTTP (or publish it with GitHub Pages):

```bash
python -m http.server 8000 --directory demo
```

Then open `http://127.0.0.1:8000`. Query results are precomputed fixtures
for the selected snapshot.
""",
        encoding="utf-8",
    )
    _audit_bundle(output)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Export a sanitized static Anchor Explorer demo")
    parser.add_argument("--db-path", type=Path, required=True)
    parser.add_argument("--query-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("demo"))
    parser.add_argument("--workflow-exec-id")
    parser.add_argument("--force", action="store_true", help="Replace an existing output directory")
    args = parser.parse_args()
    output = export_demo(
        args.db_path,
        args.query_dir,
        args.output,
        workflow_exec_id=args.workflow_exec_id,
        force=args.force,
    )
    manifest = json.loads((output / "data" / "manifest.json").read_text(encoding="utf-8"))
    graph = json.loads(
        (output / "data" / "graphs" / f"{quote(manifest['workflow_exec_id'], safe='')}.json").read_text(
            encoding="utf-8"
        )
    )
    print(f"Static demo exported to {output}")
    print(f"Execution: Run {manifest['workflow_exec_id'][:8]}")
    print(f"Graph: {len(graph.get('nodes', []))} nodes, {len(graph.get('edges', []))} relations")
    print("Privacy audit: passed")


if __name__ == "__main__":
    main()
