-- Q4: Upstream task and attribute lineage for the effect estimate.
-- Parameters: :workflow_exec_id and :workflow_id. NULL searches the selected
-- workflow scope, which may be one execution, one workflow, or the database.
--
-- The recursive relation contains only task identifiers and uses UNION
-- (distinct) to avoid expanding repeated attribute values or cycles.

WITH RECURSIVE
effect_tasks AS (
    SELECT
        te.task_exec_id AS effect_task_exec_id,
        te.workflow_exec_id,
        task.name AS effect_task_name
    FROM task_executions AS te
    JOIN tasks AS task ON task.task_id = te.task_id
    JOIN workflow_executions AS workflow
      ON workflow.workflow_exec_id = te.workflow_exec_id
    WHERE substr(task.name, 1, length('run_estimate_effect__'))
          = 'run_estimate_effect__'
      AND (:workflow_exec_id IS NULL OR te.workflow_exec_id = :workflow_exec_id)
      AND (:workflow_id IS NULL OR workflow.workflow_id = :workflow_id)
),
task_inputs AS (
    SELECT DISTINCT
        te.workflow_exec_id,
        te.task_exec_id AS downstream_task_exec_id,
        value.source_task_exec_id AS upstream_task_exec_id,
        relation.name AS relation_name,
        attribute.name AS attribute_name,
        value.value_json AS attribute_value
    FROM task_executions AS te
    JOIN attribute_relations AS attribute_relation
      ON attribute_relation.relation_id = te.input_relation_id
    JOIN attribute_values AS value
      ON value.attribute_value_id = attribute_relation.attribute_value_id
    JOIN attributes AS attribute
      ON attribute.attribute_id = attribute_relation.attribute_id
    LEFT JOIN relations AS relation
      ON relation.relation_id = attribute_relation.relation_id
    JOIN workflow_executions AS workflow
      ON workflow.workflow_exec_id = te.workflow_exec_id
    WHERE value.source_task_exec_id IS NOT NULL
      AND value.source_task_exec_id <> te.task_exec_id
      AND (:workflow_exec_id IS NULL OR te.workflow_exec_id = :workflow_exec_id)
      AND (:workflow_id IS NULL OR workflow.workflow_id = :workflow_id)
),
reachable(effect_task_exec_id, upstream_task_exec_id) AS (
    SELECT
        effect.effect_task_exec_id,
        input.upstream_task_exec_id
    FROM effect_tasks AS effect
    JOIN task_inputs AS input
      ON input.downstream_task_exec_id = effect.effect_task_exec_id

    UNION

    SELECT
        reachable.effect_task_exec_id,
        input.upstream_task_exec_id
    FROM reachable
    JOIN task_inputs AS input
      ON input.downstream_task_exec_id = reachable.upstream_task_exec_id
)
SELECT
    reachable.effect_task_exec_id,
    effect.effect_task_name,
    effect.workflow_exec_id,
    reachable.upstream_task_exec_id,
    upstream_task.name AS upstream_task,
    upstream_exec.status AS upstream_status,
    CASE
        WHEN direct.upstream_task_exec_id IS NOT NULL THEN 1
        ELSE 0
    END AS direct_input_to_effect,
    group_concat(DISTINCT direct.relation_name) AS direct_relations,
    group_concat(DISTINCT direct.attribute_name) AS direct_attributes
FROM reachable
JOIN effect_tasks AS effect
  ON effect.effect_task_exec_id = reachable.effect_task_exec_id
LEFT JOIN task_executions AS upstream_exec
  ON upstream_exec.task_exec_id = reachable.upstream_task_exec_id
LEFT JOIN tasks AS upstream_task
  ON upstream_task.task_id = upstream_exec.task_id
LEFT JOIN task_inputs AS direct
  ON direct.downstream_task_exec_id = reachable.effect_task_exec_id
 AND direct.upstream_task_exec_id = reachable.upstream_task_exec_id
GROUP BY
    reachable.effect_task_exec_id,
    effect.effect_task_name,
    effect.workflow_exec_id,
    reachable.upstream_task_exec_id,
    upstream_task.name,
    upstream_exec.status,
    direct_input_to_effect
ORDER BY reachable.effect_task_exec_id, direct_input_to_effect DESC,
         reachable.upstream_task_exec_id;
