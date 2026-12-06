# Anchor TODO

## Provenance

- [x] Migrate the remaining BeeAI examples from the legacy collector to `SpanCollector`.
- [x] Remove the legacy collector, persistence adapters, and interaction-oriented model after all examples and tests use the canonical model.
- [x] Finish the interaction-centric explorer and hierarchy view against the canonical SQLite schema.
- [x] Adapt Sailor queries and the BeeAI provenance adapter to `participants`, `interactions` and `task_executions`.

## Deferred

- [ ] Expand Sailor integration and behavioral tests, including provenance-backed recommendations across multiple workflow executions.
- [ ] Add distributed runtime/resource propagation for tasks executed in separate workers or MCP servers.
- [ ] Scope capability declarations to a workflow execution (or otherwise retain their execution provenance). The current hierarchy view reads global participant/capability records, so reusing a participant such as `orchestrator_agent` can display capabilities from another use case; this is a known visualization limitation and does not change the selected run's interaction flow.
