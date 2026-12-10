from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from anchor.prov.mapper import anchor2prov
from anchor.visualization.repository import ProvenanceRepository, default_database_path, default_query_directory


# Keep the CLI consistent with the BeeAI examples: an explicit shell
# variable still wins, while a project-local .env supplies the default when
# the UI is started directly with ``uv run``.
try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional outside the UI extra
    pass
else:
    load_dotenv(Path(__file__).resolve().parents[3] / ".env")


STATIC_DIR = Path(__file__).with_name("static")


def create_app(
    database_path: str | Path | None = None,
    query_directory: str | Path | None = None,
) -> FastAPI:
    repository = ProvenanceRepository(database_path)
    resolved_query_directory = query_directory or default_query_directory()
    app = FastAPI(title="Anchor Provenance Explorer", version="0.1.0")
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        # The explorer is commonly run from a local development server while
        # the static bundle changes between runs.  Do not let the browser keep
        # serving an older index that does not contain the current controls
        # (for example, the Provenance queries mode).
        return FileResponse(
            STATIC_DIR / "index.html",
            headers={"Cache-Control": "no-store, max-age=0"},
        )

    @app.get("/api/workflows")
    def workflows() -> dict:
        try:
            return {"database": str(repository.database_path), "workflows": repository.workflows()}
        except (FileNotFoundError, RuntimeError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/workflows/{workflow_exec_id}/graph")
    def graph(workflow_exec_id: str, include_interactions: bool = Query(True)) -> dict:
        del include_interactions  # Reserved for the semantic/full graph toggle in the next iteration.
        try:
            return repository.graph(workflow_exec_id)
        except (FileNotFoundError, RuntimeError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/workflows/{workflow_exec_id}/prov")
    def prov_document(workflow_exec_id: str) -> JSONResponse:
        """Return the current execution as W3C PROV-JSON without writing a file."""

        try:
            document = anchor2prov(repository.database_path, workflow_exec_id)
            serialized = document.serialize(format="json")
            return JSONResponse(content=json.loads(serialized))
        except (FileNotFoundError, RuntimeError, KeyError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/query-catalog")
    def query_catalog() -> dict[str, Any]:
        try:
            return repository.query_catalog(resolved_query_directory)
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/workflows/{workflow_exec_id}/profile")
    def workflow_profile(workflow_exec_id: str) -> dict[str, Any]:
        try:
            return repository.workflow_profile(workflow_exec_id, resolved_query_directory)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/queries/{query_id}")
    def execute_query(
        query_id: str,
        request: dict[str, Any] | None = Body(default=None),
    ) -> dict[str, Any]:
        request = request or {}
        parameters = request.get("parameters", request.get("params", {}))
        if not isinstance(parameters, dict):
            raise HTTPException(status_code=422, detail="Query parameters must be an object.")
        selected_workflow_exec_id = request.get("workflow_exec_id") or parameters.get("workflow_exec_id")
        requested_scope = request.get("scope")
        if requested_scope is not None and not isinstance(requested_scope, str):
            raise HTTPException(status_code=422, detail="Query scope must be a string.")
        try:
            return repository.run_query(
                query_id,
                parameters=parameters,
                query_directory=resolved_query_directory,
                row_limit=request.get("row_limit"),
                scope=requested_scope,
                selected_workflow_exec_id=selected_workflow_exec_id,
            )
        except (FileNotFoundError, KeyError, RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Anchor provenance explorer")
    parser.add_argument("--db-path", type=Path, default=default_database_path())
    parser.add_argument("--query-dir", type=Path, default=default_query_directory())
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    import uvicorn

    uvicorn.run(create_app(args.db_path, args.query_dir), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
