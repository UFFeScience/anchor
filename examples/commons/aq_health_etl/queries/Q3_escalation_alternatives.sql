-- Q3: Agent escalation chain and alternative capabilities for failed tasks.
-- Parameters:
--   :workflow_exec_id (NULL searches all workflows)
--   :workflow_id (NULL searches all workflow definitions)
--   :failed_task_exec_id (NULL returns all failed task executions in scope)

WITH RECURSIVE
failed_tasks AS (
    SELECT
        te.task_exec_id,
        te.workflow_exec_id,
        te.status,
        task.name AS task_name,
        substr(substr(task.name, 5), 1,
               instr(substr(task.name, 5), '__') - 1) AS activity,
        substr(substr(task.name, 5),
               instr(substr(task.name, 5), '__') + 2) AS failed_implementation,
        COALESCE(interaction.source_participant_id,
                 te.assigned_to_participant_id) AS failed_agent_id
    FROM task_executions AS te
    JOIN tasks AS task ON task.task_id = te.task_id
    JOIN workflow_executions AS workflow
      ON workflow.workflow_exec_id = te.workflow_exec_id
    LEFT JOIN interactions AS interaction
      ON interaction.interaction_id = te.created_by_interaction_id
    WHERE te.status = 'failed'
      AND substr(task.name, 1, 4) = 'run_'
      AND instr(substr(task.name, 5), '__') > 0
      AND (:workflow_exec_id IS NULL OR te.workflow_exec_id = :workflow_exec_id)
      AND (:workflow_id IS NULL OR workflow.workflow_id = :workflow_id)
      AND (:failed_task_exec_id IS NULL OR te.task_exec_id = :failed_task_exec_id)
),
agent_chain(
    failed_task_exec_id,
    workflow_exec_id,
    activity,
    failed_implementation,
    agent_id,
    depth,
    path
) AS (
    SELECT
        failed.task_exec_id,
        failed.workflow_exec_id,
        failed.activity,
        failed.failed_implementation,
        agent.participant_id,
        0,
        '|' || agent.participant_id || '|'
    FROM failed_tasks AS failed
    JOIN participants AS agent
      ON agent.participant_id = failed.failed_agent_id
     AND agent.type = 'agent'

    UNION ALL

    SELECT
        chain.failed_task_exec_id,
        chain.workflow_exec_id,
        chain.activity,
        chain.failed_implementation,
        supervisor.participant_id,
        chain.depth + 1,
        chain.path || supervisor.participant_id || '|'
    FROM agent_chain AS chain
    JOIN participants AS current_agent
      ON current_agent.participant_id = chain.agent_id
    JOIN participants AS supervisor
      ON supervisor.participant_id = current_agent.supervisor_id
     AND supervisor.type = 'agent'
    WHERE chain.depth < 50
      AND instr(chain.path, '|' || supervisor.participant_id || '|') = 0
),
alternatives AS (
    SELECT DISTINCT
        capability.owner_participant_id,
        tool.name AS alternative_implementation
    FROM capabilities AS capability
    JOIN participants AS tool
      ON tool.participant_id = capability.target_participant_id
     AND tool.type = 'tool'
    WHERE capability.type = 'tool_access'
      AND instr(tool.name, '__') > 0
)
SELECT
    chain.workflow_exec_id,
    chain.failed_task_exec_id,
    chain.activity,
    chain.failed_implementation,
    chain.depth AS escalation_depth,
    agent.name AS escalation_agent,
    supervisor.name AS supervisor_agent,
    alternatives.alternative_implementation,
    CASE
        WHEN alternatives.alternative_implementation IS NULL THEN NULL
        WHEN alternatives.alternative_implementation =
             chain.activity || '__' || chain.failed_implementation THEN 1
        ELSE 0
    END AS is_failed_implementation,
    failed_tasks.status AS failed_status
FROM agent_chain AS chain
JOIN participants AS agent
  ON agent.participant_id = chain.agent_id
LEFT JOIN participants AS supervisor
  ON supervisor.participant_id = agent.supervisor_id
LEFT JOIN alternatives
  ON alternatives.owner_participant_id = chain.agent_id
 AND substr(alternatives.alternative_implementation, 1,
            instr(alternatives.alternative_implementation, '__') - 1)
     = chain.activity
JOIN failed_tasks
  ON failed_tasks.task_exec_id = chain.failed_task_exec_id
ORDER BY chain.failed_task_exec_id, chain.depth,
         alternatives.alternative_implementation;
