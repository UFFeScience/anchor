"""Compact handoffs for the AQ-Health workflow.

BeeAI's regular HandoffTool forwards the coordinator's complete conversation to
the specialist.  This case study deliberately passes only the coordinator's
small task envelope, keeping large artifact maps out of unrelated agent
contexts while preserving the multi-agent hierarchy in the telemetry.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Self

from beeai_framework.agents.base import BaseAgent
from beeai_framework.context import RunContext
from beeai_framework.emitter import Emitter
from beeai_framework.runnable import Runnable
from beeai_framework.tools import StringToolOutput, Tool, ToolRunOptions
from beeai_framework.tools.handoff import HandoffSchema
from beeai_framework.utils.cloneable import Cloneable
from beeai_framework.utils.strings import to_safe_word


ROLE_REQUIRED_ARTIFACTS: dict[str, tuple[str, ...]] = {
    "ingestion_agent": (
        "raw_vendor_a",
        "raw_vendor_b",
        "station_registry",
        "districts",
        "weather_hourly",
        "weather_stations",
        "hospital_admissions",
        "vendor_metadata",
        "readings_harmonized",
        "schema_mapping",
        "readings_units",
        "readings_timed",
    ),
    "integration_agent": (
        "readings_resolved",
        "station_districts",
        "district_weather_daily",
        "district_admissions_daily",
    ),
    "cleaning_agent": ("readings_dedup", "readings_clean", "hourly_station"),
    "analytics_agent": ("district_daily", "aqi_daily", "analysis_table", "effect_estimate"),
    "delivery_agent": ("quality_report", "warehouse_manifest"),
}

_ARTIFACT_TO_ACTIVITY = {
    artifact: activity
    for activity, artifacts in ROLE_REQUIRED_ARTIFACTS.items()
    for artifact in artifacts
}


class HandoffToolOutput(StringToolOutput):
    """String output carrying internal completion status for the BeeAI adapter."""

    def __init__(self, result: str = "", *, failure: dict[str, Any] | None = None) -> None:
        super().__init__(result)
        self.anchor_failure = failure


class IsolatedHandoffTool(Tool[HandoffSchema, ToolRunOptions, StringToolOutput]):
    """Delegate a compact task envelope without propagating coordinator memory."""

    def __init__(
        self,
        target: Runnable[Any],
        *,
        name: str,
        description: str,
        state: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self._target = target
        self._name = to_safe_word(name)
        self._description = description
        # Shared only as a compact artifact envelope, never as agent memory.
        self._state = state if state is not None else {"run_id": "default", "artifacts": {}}

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    @property
    def input_schema(self) -> type[HandoffSchema]:
        return HandoffSchema

    async def _run(
        self,
        input: HandoffSchema,
        options: ToolRunOptions | None,
        context: RunContext,
    ) -> StringToolOutput:
        target: Runnable[Any] = (
            await self._target.clone() if isinstance(self._target, Cloneable) else self._target
        )
        if isinstance(target, BaseAgent):
            target.memory.reset()
            envelope = {
                "run_id": self._state.get("run_id", "default"),
                "artifacts": dict(self._state.get("artifacts", {})),
            }
            task = (
                f"SPECIALIST CONTRACT:\n{target.meta.description}\n\n"
                "REQUIRED WORKFLOW ENVELOPE (authoritative; preserve exact paths):\n"
                f"{json.dumps(envelope, ensure_ascii=False)}\n\n"
                f"TASK REQUEST:\n{input.task}"
            )
        else:
            task = input.task
        try:
            response = await target.run(task)
        except Exception as exc:
            self._refresh_artifacts_from_run()
            failure = self._failure_payload(
                status="failed",
                error=f"{type(exc).__name__}: {str(exc)[:500]}",
            )
            return HandoffToolOutput(self._failure_text(**failure), failure=failure)
        self._refresh_artifacts_from_run()

        missing = [
            artifact
            for artifact in ROLE_REQUIRED_ARTIFACTS.get(self._name, ())
            if artifact not in self._state.get("artifacts", {})
        ]
        if missing:
            failure = self._failure_payload(
                status="incomplete",
                missing_artifacts=missing,
            )
            return HandoffToolOutput(self._failure_text(**failure), failure=failure)

        text = response.last_message.text
        try:
            payload = json.loads(text)
        except (TypeError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("artifacts"), dict):
            self._state.setdefault("artifacts", {}).update(payload["artifacts"])
        # Keep intermediate coordinator context small. The next handoff
        # receives the authoritative full map from shared state.
        if self._name != "delivery_agent":
            text = json.dumps(
                {
                    "role": self._name,
                    "run_id": self._state.get("run_id", "default"),
                    "artifact_keys": sorted(self._state.get("artifacts", {})),
                },
                ensure_ascii=False,
            )
        return StringToolOutput(text)

    def _failure_payload(
        self,
        *,
        status: str,
        missing_artifacts: list[str] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        retries = self._state.setdefault("handoff_retries", {})
        retry_count = int(retries.get(self._name, 0))
        retryable = retry_count < 1
        if retryable:
            retries[self._name] = retry_count + 1
        payload: dict[str, Any] = {
            "status": status if retryable else "failed",
            "role": self._name,
            "retryable": retryable,
            "retry_count": retry_count,
        }
        if missing_artifacts:
            payload["missing_artifacts"] = missing_artifacts
            payload["missing_activities"] = sorted(
                {_ARTIFACT_TO_ACTIVITY[name] for name in missing_artifacts}
            )
        if error:
            payload["error"] = error
        return payload

    @staticmethod
    def _failure_text(**payload: Any) -> str:
        return json.dumps(payload, ensure_ascii=False)

    def _create_emitter(self) -> Emitter:
        return Emitter.root().child(namespace=["tool", "isolated_handoff"], creator=self)

    def _refresh_artifacts_from_run(self) -> None:
        """Recover artifact references without asking the model to serialize them."""
        runs_root = self._state.get("runs_root")
        run_id = self._state.get("run_id", "default")
        if not runs_root:
            return
        run_root = Path(runs_root) / run_id
        artifacts_root = run_root / "artifacts"
        if not artifacts_root.exists():
            return
        for path in artifacts_root.glob("*/*.pkl"):
            self._state.setdefault("artifacts", {})[path.stem] = str(path.relative_to(run_root))

    async def clone(self) -> Self:
        tool = self.__class__(
            self._target,
            name=self._name,
            description=self._description,
            state=self._state,
        )
        tool._cache = await self._cache.clone()
        tool.middlewares.extend(self.middlewares)
        return tool

