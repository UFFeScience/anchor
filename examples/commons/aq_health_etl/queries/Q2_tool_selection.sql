-- Q2: Declared tool availability versus observed implementation selection.
-- Parameters: :workflow_exec_id and :workflow_id. The UI can scope the
-- result to one execution, one workflow, or the complete database.
-- selection_rate is selected workflows divided by finished workflows in scope.

WITH
workflow_scope AS (
    SELECT workflow_exec_id, workflow_id
    FROM workflow_executions
    WHERE status = 'finished'
      AND (:workflow_exec_id IS NULL OR workflow_exec_id = :workflow_exec_id)
      AND (:workflow_id IS NULL OR workflow_id = :workflow_id)
),
available AS (
    SELECT DISTINCT
        owner.participant_id AS owner_participant_id,
        owner.name AS owner_agent,
        tool.participant_id AS tool_participant_id,
        tool.name AS implementation,
        substr(tool.name, 1, instr(tool.name, '__') - 1) AS activity
    FROM capabilities AS capability
    JOIN participants AS owner
      ON owner.participant_id = capability.owner_participant_id
     AND owner.type = 'agent'
    JOIN participants AS tool
      ON tool.participant_id = capability.target_participant_id
     AND tool.type = 'tool'
    WHERE capability.type = 'tool_access'
      AND instr(tool.name, '__') > 0
),
available_ranked AS (
    SELECT
        available.*,
        COUNT(*) OVER (
            PARTITION BY owner_participant_id, activity
        ) AS available_implementations
    FROM available
),
selected AS (
    SELECT
        te.workflow_exec_id,
        interaction.source_participant_id AS owner_participant_id,
        substr(substr(task.name, 5), 1,
               instr(substr(task.name, 5), '__') - 1) AS activity,
        substr(task.name, 5) AS implementation,
        te.status,
        COALESCE(
            json_extract(te.telemetry_json, '$.extra_metrics.call_telemetry.wall_time_ms'),
            json_extract(te.telemetry_json, '$.extra_metrics.wall_time_ms')
        ) AS task_wall_ms
    FROM task_executions AS te
    JOIN workflow_scope AS workflow
      ON workflow.workflow_exec_id = te.workflow_exec_id
    JOIN tasks AS task ON task.task_id = te.task_id
    LEFT JOIN interactions AS interaction
      ON interaction.interaction_id = te.created_by_interaction_id
    WHERE substr(task.name, 1, 4) = 'run_'
      AND instr(substr(task.name, 5), '__') > 0
),
workflow_count AS (
    SELECT COUNT(*) AS total_finished_workflows
    FROM workflow_scope
)
SELECT
    available.owner_agent,
    available.activity,
    available.implementation,
    available.available_implementations,
    workflow_count.total_finished_workflows,
    COUNT(DISTINCT selected.workflow_exec_id) AS selected_workflows,
    ROUND(
        CAST(COUNT(DISTINCT selected.workflow_exec_id) AS REAL)
        / NULLIF(workflow_count.total_finished_workflows, 0),
        6
    ) AS selection_rate,
    COUNT(selected.implementation) AS selected_task_executions,
    SUM(CASE WHEN selected.status = 'completed' THEN 1 ELSE 0 END)
        AS completed_task_executions,
    SUM(CASE WHEN selected.status = 'failed' THEN 1 ELSE 0 END)
        AS failed_task_executions,
    ROUND(AVG(selected.task_wall_ms), 3) AS mean_task_wall_ms
FROM available_ranked AS available
CROSS JOIN workflow_count
LEFT JOIN selected
  ON selected.owner_participant_id = available.owner_participant_id
 AND selected.activity = available.activity
 AND selected.implementation = available.implementation
GROUP BY
    available.owner_agent,
    available.activity,
    available.implementation,
    available.available_implementations,
    workflow_count.total_finished_workflows
ORDER BY available.activity, available.owner_agent, selection_rate DESC,
         available.implementation;
