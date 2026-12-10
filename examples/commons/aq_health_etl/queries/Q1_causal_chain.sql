-- Q1: Causal chain for the outlier-detection activity.
-- Parameters: :workflow_exec_id and :workflow_id. NULL searches the selected
-- workflow scope, which may be one execution, one workflow, or the database.
-- The result is ordered from the causal root toward the selected task.

WITH RECURSIVE
target_tasks AS (
    SELECT
        te.task_exec_id,
        te.workflow_exec_id,
        te.created_by_interaction_id
    FROM task_executions AS te
    JOIN tasks AS t ON t.task_id = te.task_id
    JOIN workflow_executions AS workflow
      ON workflow.workflow_exec_id = te.workflow_exec_id
    WHERE substr(t.name, 1, length('run_detect_outliers__'))
          = 'run_detect_outliers__'
      AND (:workflow_exec_id IS NULL OR te.workflow_exec_id = :workflow_exec_id)
      AND (:workflow_id IS NULL OR workflow.workflow_id = :workflow_id)
),
starting_interactions AS (
    SELECT DISTINCT
        tt.task_exec_id AS root_task_exec_id,
        i.interaction_id
    FROM target_tasks AS tt
    JOIN interactions AS i
      ON i.interaction_id = tt.created_by_interaction_id
      OR i.related_task_exec_id = tt.task_exec_id
),
chain(root_task_exec_id, interaction_id, depth, path) AS (
    SELECT
        root_task_exec_id,
        interaction_id,
        0,
        '|' || interaction_id || '|'
    FROM starting_interactions

    UNION ALL

    SELECT
        c.root_task_exec_id,
        parent.interaction_id,
        c.depth + 1,
        c.path || parent.interaction_id || '|'
    FROM chain AS c
    JOIN interactions AS child
      ON child.interaction_id = c.interaction_id
    JOIN interactions AS parent
      ON parent.interaction_id = child.caused_by_interaction_id
    WHERE c.depth < 100
      AND instr(c.path, '|' || parent.interaction_id || '|') = 0
)
SELECT DISTINCT
    c.root_task_exec_id,
    c.depth AS causal_depth_from_target,
    i.interaction_id,
    i.type AS interaction_type,
    i.timestamp,
    source.name AS source_participant,
    target.name AS target_participant,
    t.name AS related_task,
    i.related_task_exec_id,
    i.based_on_intention_id,
    intention.goal AS intention_goal,
    i.caused_by_interaction_id
FROM chain AS c
JOIN interactions AS i ON i.interaction_id = c.interaction_id
LEFT JOIN participants AS source
  ON source.participant_id = i.source_participant_id
LEFT JOIN participants AS target
  ON target.participant_id = i.target_participant_id
LEFT JOIN task_executions AS te
  ON te.task_exec_id = i.related_task_exec_id
LEFT JOIN tasks AS t
  ON t.task_id = te.task_id
LEFT JOIN intentions AS intention
  ON intention.intention_id = i.based_on_intention_id
ORDER BY c.root_task_exec_id, c.depth DESC, i.timestamp;
