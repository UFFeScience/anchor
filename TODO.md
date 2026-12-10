# Anchor TODO
  
## Provenance

- [x] Migrate the remaining BeeAI examples from the legacy collector to `SpanCollector`.
- [x] Remove the legacy collector, persistence adapters, and interaction-oriented model after all examples and tests use the canonical model.
- [x] Finish the interaction-centric explorer and hierarchy view against the canonical SQLite schema.
- [x] Adapt Sailor queries and the BeeAI provenance adapter to `participants`, `interactions` and `task_executions`.

## Visualization and query TODO

- [ ] Add a read-only provenance query browser to the Explorer. It should load a directory of saved SQL queries, expose them in a menu, allow a user to run a selected query against the current SQLite database, and render the result as a table. Ad-hoc SQL should be restricted to read-only statements with a row limit.
- [ ] Improve UI

## Candidate provenance questions

- Which capability/tool alternatives were available for each activity, which implementation did the agent select, and what was the observed task outcome and runtime?

## Deferred follow-up

- [ ] Expand Sailor integration and behavioral tests, including provenance-backed recommendations across multiple workflow executions.
- [ ] Add distributed runtime/resource propagation for tasks executed in separate workers or MCP servers.
- [ ] Scope capability declarations to a workflow execution (or otherwise retain their execution provenance). The current hierarchy view reads global participant/capability records, so reusing a participant such as `orchestrator_agent` can display capabilities from another use case; this is a known visualization limitation and does not change the selected run's interaction flow.
