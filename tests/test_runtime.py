import time
import unittest

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from anchor.telemetry.runtime import RuntimeMeasurement, anchor_task, runtime_resource_attributes


class RuntimeTelemetryTests(unittest.TestCase):
    def test_measurement_emits_cpu_and_memory_attributes(self):
        measurement = RuntimeMeasurement.start()
        time.sleep(0.001)
        attributes = measurement.finish().as_attributes("task")

        self.assertIn("anchor.task.cpu_time_ms", attributes)
        self.assertIn("anchor.task.memory_rss_start_mb", attributes)
        self.assertGreaterEqual(attributes["anchor.task.cpu_time_ms"], 0.0)

    def test_resource_attributes_describe_kubernetes_when_env_is_present(self):
        attributes = runtime_resource_attributes(
            {
                "KUBERNETES_SERVICE_HOST": "10.0.0.1",
                "POD_NAME": "anchor-worker-1",
                "NODE_NAME": "node-a",
                "POD_NAMESPACE": "experiments",
            }
        )

        self.assertEqual(attributes["anchor.execution.mode"], "kubernetes")
        self.assertEqual(attributes["k8s.pod.name"], "anchor-worker-1")
        self.assertEqual(attributes["k8s.namespace.name"], "experiments")

    def test_explicit_otel_resource_attributes_are_preserved(self):
        attributes = runtime_resource_attributes(
            {"OTEL_RESOURCE_ATTRIBUTES": "deployment.environment=staging,cloud.provider=aws"}
        )

        self.assertEqual(attributes["deployment.environment"], "staging")
        self.assertEqual(attributes["cloud.provider"], "aws")

    def test_anchor_task_creates_an_otel_span_with_runtime_attributes(self):
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))

        with anchor_task("align_sequences", tracer=provider.get_tracer("test")):
            pass

        span = exporter.get_finished_spans()[0]
        self.assertEqual(span.attributes["openinference.span.kind"], "TOOL")
        self.assertEqual(span.attributes["tool.name"], "align_sequences")
        self.assertIn("anchor.task_exec_id", span.attributes)
        self.assertIn("anchor.task.cpu_time_ms", span.attributes)
        self.assertIn("anchor.task.memory_peak_mb", span.attributes)


if __name__ == "__main__":
    unittest.main()
