"""Framework-agnostic runtime telemetry for Anchor executions.

Framework adapters start a :class:`RuntimeMeasurement` and write its result
to the span they already own.  This module contains no BeeAI-specific code.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import os
import platform
import socket
import threading
import time
from typing import Any, Iterator, Mapping, Optional
from uuid import uuid4

from opentelemetry import trace as trace_api
from opentelemetry.trace import Span


TASK_EXECUTION_ID_ATTRIBUTE = "anchor.task_exec_id"


def _process_metrics() -> tuple[float, float]:
    """Return process CPU seconds and resident memory in bytes."""

    try:
        import psutil

        process = psutil.Process(os.getpid())
        cpu = process.cpu_times()
        return float(cpu.user + cpu.system), float(process.memory_info().rss)
    except (ImportError, OSError, AttributeError):
        # Keep instrumentation usable in minimal Python images.
        return float(time.process_time()), 0.0


def _process_memory() -> float:
    try:
        import psutil

        return float(psutil.Process(os.getpid()).memory_info().rss)
    except (ImportError, OSError, AttributeError):
        return 0.0


@dataclass
class RuntimeMeasurement:
    """Measurements for one execution interval."""

    started_at: float
    ended_at: Optional[float] = None
    cpu_seconds_start: float = 0.0
    cpu_seconds_end: Optional[float] = None
    memory_rss_start_bytes: float = 0.0
    memory_rss_end_bytes: Optional[float] = None
    memory_peak_bytes: float = 0.0
    extra_metrics: dict[str, Any] = field(default_factory=dict)
    sample_interval_seconds: float = 0.05
    _stop_sampling: threading.Event = field(default_factory=threading.Event, repr=False)
    _sampling_thread: Optional[threading.Thread] = field(default=None, repr=False)

    @classmethod
    def start(cls) -> "RuntimeMeasurement":
        cpu, rss = _process_metrics()
        measurement = cls(
            started_at=time.perf_counter(),
            cpu_seconds_start=cpu,
            memory_rss_start_bytes=rss,
            memory_peak_bytes=rss,
        )
        if rss > 0 and measurement.sample_interval_seconds > 0:
            measurement._sampling_thread = threading.Thread(
                target=measurement._sample_peak_memory,
                name="anchor-runtime-sampler",
                daemon=True,
            )
            measurement._sampling_thread.start()
        return measurement

    def _sample_peak_memory(self) -> None:
        while not self._stop_sampling.wait(self.sample_interval_seconds):
            self.memory_peak_bytes = max(self.memory_peak_bytes, _process_memory())

    def finish(self) -> "RuntimeMeasurement":
        if self.ended_at is not None:
            return self
        self._stop_sampling.set()
        if self._sampling_thread is not None:
            self._sampling_thread.join(timeout=max(self.sample_interval_seconds * 2, 0.1))
        self.ended_at = time.perf_counter()
        self.cpu_seconds_end, self.memory_rss_end_bytes = _process_metrics()
        self.memory_peak_bytes = max(
            self.memory_peak_bytes,
            self.memory_rss_start_bytes,
            self.memory_rss_end_bytes or 0.0,
        )
        return self

    @property
    def wall_seconds(self) -> float:
        return max((self.ended_at or time.perf_counter()) - self.started_at, 0.0)

    @property
    def cpu_time_ms(self) -> float:
        end = self.cpu_seconds_end if self.cpu_seconds_end is not None else _process_metrics()[0]
        return max(end - self.cpu_seconds_start, 0.0) * 1000.0

    @property
    def cpu_usage_percent(self) -> float:
        if self.wall_seconds <= 0:
            return 0.0
        return self.cpu_time_ms / 1000.0 / self.wall_seconds * 100.0

    def as_attributes(self, scope: str) -> dict[str, Any]:
        """Return namespaced OTel attributes for ``task`` or ``workflow``."""

        self.finish()
        prefix = f"anchor.{scope}"
        return {
            f"{prefix}.cpu_time_ms": self.cpu_time_ms,
            f"{prefix}.cpu_usage_percent": self.cpu_usage_percent,
            f"{prefix}.memory_rss_start_mb": self.memory_rss_start_bytes / (1024 * 1024),
            f"{prefix}.memory_rss_end_mb": (self.memory_rss_end_bytes or 0.0) / (1024 * 1024),
            f"{prefix}.memory_peak_mb": self.memory_peak_bytes / (1024 * 1024),
            f"{prefix}.wall_time_ms": self.wall_seconds * 1000.0,
            **self.extra_metrics,
        }


def runtime_resource_attributes(environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Build static placement attributes for an OTel ``Resource``."""

    env = dict(os.environ if environ is None else environ)
    pod_name = env.get("POD_NAME") or env.get("K8S_POD_NAME")
    node_name = env.get("NODE_NAME") or env.get("K8S_NODE_NAME")
    cluster_name = env.get("CLUSTER_NAME") or env.get("K8S_CLUSTER_NAME")
    namespace = env.get("POD_NAMESPACE") or env.get("K8S_NAMESPACE")
    cloud_provider = env.get("CLOUD_PROVIDER")
    cloud_region = env.get("CLOUD_REGION") or env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION")
    container_id = env.get("CONTAINER_ID")

    if pod_name or node_name or env.get("KUBERNETES_SERVICE_HOST"):
        mode = "kubernetes"
    elif container_id or os.path.exists("/.dockerenv"):
        mode = "container"
    elif cloud_provider or cloud_region:
        mode = "cloud"
    else:
        mode = "local"

    attributes = {
        "anchor.execution.mode": mode,
        "host.name": socket.gethostname(),
        "host.arch": platform.machine(),
        "host.cpu.count": os.cpu_count() or 1,
        "os.type": platform.system().lower(),
        "os.version": platform.version(),
        "process.pid": os.getpid(),
        "process.runtime.name": platform.python_implementation(),
        "process.runtime.version": platform.python_version(),
        **({"container.id": container_id} if container_id else {}),
        **({"k8s.pod.name": pod_name} if pod_name else {}),
        **({"k8s.node.name": node_name} if node_name else {}),
        **({"k8s.cluster.name": cluster_name} if cluster_name else {}),
        **({"k8s.namespace.name": namespace} if namespace else {}),
        **({"cloud.provider": cloud_provider} if cloud_provider else {}),
        **({"cloud.region": cloud_region} if cloud_region else {}),
    }

    # Honor standard OTel resource configuration while retaining automatic
    # local/cluster detection as the default.
    configured = env.get("OTEL_RESOURCE_ATTRIBUTES", "")
    for item in configured.split(","):
        key, separator, value = item.partition("=")
        if separator and key.strip() and value.strip():
            attributes[key.strip()] = value.strip()
    if env.get("OTEL_SERVICE_NAME"):
        attributes["service.name"] = env["OTEL_SERVICE_NAME"]
    return attributes


def set_span_attributes(span: Any, attributes: Mapping[str, Any]) -> None:
    """Set attributes on either an OTel span or BeeAI's SpanWrapper."""

    if hasattr(span, "set_attributes"):
        span.set_attributes(dict(attributes))
    else:
        for key, value in attributes.items():
            span.set_attribute(key, value)


@contextmanager
def anchor_task(
    name: str,
    *,
    tracer: Any = None,
    attributes: Optional[Mapping[str, Any]] = None,
) -> Iterator[Span]:
    """Instrument an arbitrary Python task with an Anchor-compatible span."""

    tracer = tracer or trace_api.get_tracer("anchor.task")
    with tracer.start_as_current_span(name) as span:
        set_span_attributes(
            span,
            {
                "openinference.span.kind": "TOOL",
                "tool.name": name,
                TASK_EXECUTION_ID_ATTRIBUTE: str(uuid4()),
                **(dict(attributes) if attributes else {}),
            },
        )
        measurement = RuntimeMeasurement.start()
        try:
            yield span
        finally:
            set_span_attributes(span, measurement.finish().as_attributes("task"))


@contextmanager
def anchor_workflow(
    name: str,
    *,
    tracer: Any = None,
    attributes: Optional[Mapping[str, Any]] = None,
) -> Iterator[Span]:
    """Instrument an arbitrary Python workflow and its runtime environment."""

    tracer = tracer or trace_api.get_tracer("anchor.workflow")
    with tracer.start_as_current_span(name) as span:
        set_span_attributes(
            span,
            {
                "openinference.span.kind": "AGENT",
                "agent.name": name,
                **(dict(attributes) if attributes else {}),
            },
        )
        measurement = RuntimeMeasurement.start()
        try:
            yield span
        finally:
            set_span_attributes(span, measurement.finish().as_attributes("workflow"))


__all__ = [
    "RuntimeMeasurement",
    "TASK_EXECUTION_ID_ATTRIBUTE",
    "anchor_task",
    "anchor_workflow",
    "runtime_resource_attributes",
    "set_span_attributes",
]
