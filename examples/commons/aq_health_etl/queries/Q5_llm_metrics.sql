-- Q5: Direct and subtree LLM token/latency metrics by agent.
-- Parameters: :workflow_exec_id and :workflow_id. The UI can aggregate one
-- execution, all executions of one workflow, or the complete database.

WITH RECURSIVE
agents AS (
    SELECT participant_id, name, supervisor_id
    FROM participants
    WHERE type = 'agent'
),
descendants(root_agent_id, descendant_agent_id, depth, path) AS (
    SELECT
        participant_id,
        participant_id,
        0,
        '|' || participant_id || '|'
    FROM agents

    UNION ALL

    SELECT
        descendants.root_agent_id,
        child.participant_id,
        descendants.depth + 1,
        descendants.path || child.participant_id || '|'
    FROM descendants
    JOIN agents AS child
      ON child.supervisor_id = descendants.descendant_agent_id
    WHERE descendants.depth < 50
      AND instr(descendants.path, '|' || child.participant_id || '|') = 0
),
model_calls AS (
    SELECT
        interaction.workflow_exec_id,
        interaction.interaction_id,
        interaction.source_participant_id AS agent_id,
        COALESCE(CAST(json_extract(
            interaction.payload_json,
            '$.model_call.metrics.prompt_tokens'
        ) AS INTEGER), 0) AS prompt_tokens,
        COALESCE(CAST(json_extract(
            interaction.payload_json,
            '$.model_call.metrics.completion_tokens'
        ) AS INTEGER), 0) AS completion_tokens,
        COALESCE(CAST(json_extract(
            interaction.payload_json,
            '$.model_call.metrics.total_tokens'
        ) AS INTEGER), 0) AS total_tokens,
        CAST(json_extract(
            interaction.payload_json,
            '$.model_call.metrics.latency_ms'
        ) AS REAL) AS latency_ms
    FROM interactions AS interaction
    JOIN workflow_executions AS workflow
      ON workflow.workflow_exec_id = interaction.workflow_exec_id
    WHERE interaction.type = 'model_invocation'
      AND (:workflow_exec_id IS NULL
           OR interaction.workflow_exec_id = :workflow_exec_id)
      AND (:workflow_id IS NULL OR workflow.workflow_id = :workflow_id)
)
SELECT
    root.name AS agent,
    model.workflow_exec_id,
    SUM(CASE WHEN descendants.descendant_agent_id = root.participant_id
             THEN model.prompt_tokens ELSE 0 END) AS direct_prompt_tokens,
    SUM(CASE WHEN descendants.descendant_agent_id = root.participant_id
             THEN model.completion_tokens ELSE 0 END) AS direct_completion_tokens,
    SUM(CASE WHEN descendants.descendant_agent_id = root.participant_id
             THEN model.total_tokens ELSE 0 END) AS direct_total_tokens,
    SUM(model.prompt_tokens) AS subtree_prompt_tokens,
    SUM(model.completion_tokens) AS subtree_completion_tokens,
    SUM(model.total_tokens) AS subtree_total_tokens,
    COUNT(model.interaction_id) AS subtree_llm_calls,
    ROUND(AVG(model.latency_ms), 3) AS subtree_mean_latency_ms
FROM agents AS root
JOIN descendants
  ON descendants.root_agent_id = root.participant_id
LEFT JOIN model_calls AS model
  ON model.agent_id = descendants.descendant_agent_id
GROUP BY root.participant_id, root.name, model.workflow_exec_id
HAVING COUNT(model.interaction_id) > 0
ORDER BY model.workflow_exec_id, root.name;
