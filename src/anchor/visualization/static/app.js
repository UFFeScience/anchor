let graph;
let currentElements = [];
let currentPayload;
let currentView = "interaction";

const colors = {
  workflow: "#d0ad68",
  participant: "#7f9fbd",
  task: "#9b9ac8",
  interaction: "#f2b84b",
  intention: "#d58da9",
  relation: "#718eb4",
  attribute: "#70b39e",
  attribute_value: "#b49ac7",
};

function withoutNulls(value) {
  if (Array.isArray(value)) return value.filter((item) => item !== null && item !== undefined).map(withoutNulls);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value)
        .filter(([, item]) => item !== null && item !== undefined)
        .map(([key, item]) => [key, withoutNulls(item)]),
    );
  }
  return value;
}

function formatValue(value) {
  value = withoutNulls(value);
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "object") return JSON.stringify(value, null, 2);
  return String(value);
}

function showDetails(data) {
  const details = document.getElementById("details");
  const title = data.label || data.id;
  let displayData = { ...data };
  if (data.kind === "interaction") {
    // Keep the participants at the top: they explain who performed the
    // interaction before the lower-level payload/telemetry fields.
    const { type, source_participant_name, target_participant_name, ...rest } = data;
    delete rest.source_participant_id;
    delete rest.target_participant_id;
    const participantData = {
      type,
      source_participant: source_participant_name || "—",
    };
    if (target_participant_name) participantData.target_participant = target_participant_name;
    displayData = { ...participantData, ...rest };
  }
  const rows = Object.entries(displayData)
    .filter(([key, value]) => (
      !["id", "kind", "label", "source_participant_name", "target_participant_name"].includes(key)
      && value !== null
      && value !== undefined
      && value !== ""
    ))
    .map(([key, value]) => `<div class="detail-row"><div class="detail-key">${key}</div><div class="detail-value">${escapeHtml(formatValue(value))}</div></div>`)
    .join("");
  details.className = "details";
  details.innerHTML = `<div class="detail-kind">${escapeHtml(data.kind)}</div><div class="detail-title">${escapeHtml(title)}</div><div class="detail-list">${rows}</div>`;
}

function escapeHtml(value) {
  return value.replace(/[&<>"']/g, (char) => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#039;"}[char]));
}

function renderGraph(payload) {
  currentPayload = payload;
  const visibleNodeIds = new Set(
    payload.nodes
      .filter((node) => currentView === "full" || (currentView === "interaction" ? isInteractionNode(node.data) : isHierarchyNode(node.data)))
      .map((node) => node.data.id),
  );
  const nodes = payload.nodes.filter((node) => visibleNodeIds.has(node.data.id));
  const edges = payload.edges.filter((edge) => {
    const data = edge.data;
    if (!visibleNodeIds.has(data.source) || !visibleNodeIds.has(data.target)) return false;
    if (currentView === "full") return true;
    if (currentView === "interaction") {
    return ["workflow_participant", "supervisor", "interaction_source", "interaction_target", "related_task", "task_created_by", "assigned_to", "parent_task", "caused_by", "based_on", "root"].includes(data.kind);
    }
    return ["workflow_participant", "supervisor", "capability_agent", "capability_tool"].includes(data.kind);
  });
  currentElements = [...positionNodes(nodes), ...edges];
  graph?.destroy();
  graph = cytoscape({
    container: document.getElementById("cy"),
    elements: currentElements,
    layout: { name: "preset", fit: true, padding: 90 },
    style: [
      { selector: "node", style: { "background-color": (node) => node.data("kind") === "participant" ? participantColor(node.data("type")) : colors[node.data("kind")] || "#71829f", "label": "data(label)", "color": "#e9f4fb", "font-size": 10, "text-wrap": "wrap", "text-max-width": 120, "text-valign": "bottom", "text-margin-y": 9, "border-width": 1, "border-color": "#587089", "width": 30, "height": 30 } },
      { selector: "node[kind = 'workflow']", style: { "shape": "round-rectangle", "width": 52, "height": 36, "font-size": 12, "font-weight": "bold", "border-color": "#f0cf8a" } },
      { selector: "node[kind = 'participant']", style: { "shape": "pentagon", "width": 40, "height": 40 } },
      { selector: "node[kind = 'participant'][type = 'tool']", style: { "shape": "hexagon", "width": 36, "height": 36 } },
      { selector: "node[kind = 'participant'][type = 'user']", style: { "shape": "ellipse", "width": 36, "height": 36 } },
      { selector: "node[kind = 'participant'][type = 'system']", style: { "shape": "round-rectangle", "width": 36, "height": 30 } },
      { selector: "node[kind = 'task']", style: { "shape": "rectangle", "width": 38, "height": 32 } },
      { selector: "node[kind = 'interaction']", style: { "shape": "diamond", "background-color": "#f2b84b", "border-color": "#ffe2a2", "border-width": 2, "width": 42, "height": 42, "font-size": 11, "font-weight": "bold", "text-max-width": 130, "text-margin-y": 12, "opacity": 1 } },
      { selector: "node[kind = 'intention']", style: { "shape": "star", "width": 42, "height": 42 } },
      { selector: "node[kind = 'relation']", style: { "shape": "octagon", "width": 34, "height": 34, "font-size": 9 } },
      { selector: "node[kind = 'attribute']", style: { "shape": "ellipse", "width": 30, "height": 30, "font-size": 9 } },
      { selector: "node[kind = 'attribute_value']", style: { "shape": "round-rectangle", "width": 46, "height": 26, "font-size": 8, "text-max-width": 90 } },
      { selector: "node[type = 'system'], node[type = 'user']", style: { "opacity": .82 } },
      { selector: "edge", style: { "curve-style": "bezier", "line-color": "#697480", "target-arrow-color": "#a7b0b8", "target-arrow-shape": "triangle", "width": 1, "opacity": .72 } },
      { selector: "edge[kind = 'supervisor'], edge[kind = 'workflow_participant']", style: { "line-color": "#7b8792", "target-arrow-color": "#c6ced5", "width": 1.8 } },
      { selector: "edge[kind = 'capability_agent']", style: { "line-color": "#a37fa0", "target-arrow-color": "#d4afcf", "line-style": "dashed", "width": 1.8 } },
      { selector: "edge[kind = 'capability_tool']", style: { "line-color": "#5f9382", "target-arrow-color": "#9bc2b0", "line-style": "dotted", "width": 1.8 } },
      { selector: "edge[kind = 'interaction_source'], edge[kind = 'interaction_target'], edge[kind = 'caused_by']", style: { "line-color": "#b18b45", "target-arrow-color": "#d2b66e", "width": 1.8, "opacity": .8 } },
      { selector: "edge[kind = 'related_task'], edge[kind = 'task_created_by'], edge[kind = 'assigned_to'], edge[kind = 'parent_task']", style: { "line-color": "#9e8762", "target-arrow-color": "#d7bf92", "width": 1.5 } },
      { selector: "edge[kind = 'task_input_relation'], edge[kind = 'task_output_relation']", style: { "line-color": "#8c98a7", "target-arrow-color": "#bdc5ce", "line-style": "dashed" } },
      { selector: "edge[kind = 'relation_attribute'], edge[kind = 'attribute_value']", style: { "line-color": "#789184", "target-arrow-color": "#a8c4b1", "line-style": "dotted", "opacity": .7 } },
      { selector: "edge[kind = 'caused_by']", style: { "line-style": "dashed" } },
      { selector: ".faded", style: { "opacity": .12 } },
      { selector: ".highlighted", style: { "border-width": 3, "border-color": "#ffffff", "opacity": 1 } },
    ],
  });
  graph.on("tap", "node", (event) => {
    graph.elements().removeClass("highlighted");
    event.target.addClass("highlighted");
    event.target.connectedEdges().connectedNodes().addClass("highlighted");
    showDetails(event.target.data());
  });
  graph.on("tap", (event) => { if (event.target === graph) document.getElementById("details").innerHTML = "<div class='details empty'>Click a node to inspect it.</div>"; });
  document.getElementById("summary").textContent = `${nodes.length} visible nodes · ${edges.length} relations`;
  document.getElementById("status").textContent = "";
}

function positionNodes(nodes) {
  if (currentView === "hierarchy") {
    const positions = new Map();
    const workflow = nodes.find((node) => node.data.kind === "workflow");
    if (workflow) positions.set(workflow.data.id, { x: 140, y: 80 });
    const agents = nodes.filter((node) => node.data.kind === "participant" && node.data.type === "agent");
    const tools = nodes.filter((node) => node.data.kind === "participant" && node.data.type === "tool");
    const placeColumn = (items, x) => {
      const columns = items.length > 10 ? 2 : 1;
      items.forEach((node, index) => {
        const column = index % columns;
        const row = Math.floor(index / columns);
        positions.set(node.data.id, { x: x + column * 150, y: 170 + row * 112 });
      });
    };
    placeColumn(agents, 330);
    placeColumn(tools, 720);
    for (const node of nodes) node.position = positions.get(node.data.id) || { x: 140, y: 80 };
    return nodes;
  }
  const laneOrder = currentView === "interaction"
    ? ["workflow", "participant", "interaction", "task", "intention"]
    : currentView === "hierarchy"
      ? ["workflow", "participant"]
      : ["workflow", "participant", "task", "interaction", "intention", "relation", "attribute", "attribute_value"];
  const laneX = Object.fromEntries(laneOrder.map((kind, index) => [kind, 130 + index * 220]));
  const grouped = new Map(laneOrder.map((kind) => [kind, []]));
  nodes.forEach((node) => grouped.get(node.data.kind)?.push(node));
  const positions = new Map();
  for (const kind of laneOrder) {
    const lane = grouped.get(kind) || [];
    const columns = lane.length > 12 ? 2 : 1;
    const rowGap = ["interaction", "attribute", "attribute_value"].includes(kind) ? 96 : 124;
    lane.forEach((node, index) => {
      const column = index % columns;
      const row = Math.floor(index / columns);
      positions.set(node.data.id, {
        x: laneX[kind] + column * 145,
        y: 100 + row * rowGap,
      });
    });
  }
  const maxY = Math.max(...Array.from(positions.values()).map((position) => position.y), 100);
  for (const node of nodes) {
    const position = positions.get(node.data.id) || { x: 100, y: maxY / 2 };
    if (node.data.kind === "workflow") {
      position.y = currentView === "interaction" ? 58 : maxY / 2;
      if (currentView === "interaction") position.x = laneX.interaction;
    }
    node.position = position;
  }
  return nodes;
}

function isHierarchyNode(data) {
  if (data.kind === "workflow") return true;
  return data.kind === "participant" && ["agent", "tool"].includes(data.type);
}

function isInteractionNode(data) {
  return ["workflow", "participant", "interaction", "task", "intention"].includes(data.kind);
}

function participantColor(type) {
  if (type === "agent") return "#7f9fbd";
  if (type === "tool") return "#69a9a1";
  if (type === "user") return "#8f9fb4";
  if (type === "system") return "#7e8fa6";
  return "#71829a";
}

async function loadWorkflows() {
  const response = await fetch("/api/workflows");
  const payload = await response.json();
  if (!response.ok) {
    const detail = payload.detail || `API returned HTTP ${response.status}`;
    document.getElementById("status").textContent = detail;
    document.getElementById("summary").textContent = "No provenance database loaded.";
    return;
  }
  const select = document.getElementById("workflow-select");
  select.innerHTML = "";
  payload.workflows.forEach((workflow) => {
    const option = document.createElement("option");
    option.value = workflow.workflow_exec_id;
    option.textContent = `${workflow.status} · Run ${workflow.workflow_exec_id.slice(0, 8)}`;
    option.title = workflow.goal || workflow.workflow_exec_id;
    select.appendChild(option);
  });
  if (payload.workflows.length) await loadGraph(payload.workflows[0].workflow_exec_id);
  else document.getElementById("status").textContent = "No workflow executions found.";
}

async function loadGraph(workflowId) {
  document.getElementById("status").textContent = "Loading graph…";
  const response = await fetch(`/api/workflows/${encodeURIComponent(workflowId)}/graph`);
  if (!response.ok) {
    let message = await response.text();
    try { message = JSON.parse(message).detail || message; } catch (_) { /* keep response text */ }
    document.getElementById("status").textContent = message;
    return;
  }
  renderGraph(await response.json());
}

document.getElementById("workflow-select").addEventListener("change", (event) => loadGraph(event.target.value));
document.getElementById("fit-button").addEventListener("click", () => graph?.fit(undefined, 50));
document.querySelectorAll(".view-button").forEach((button) => {
  button.addEventListener("click", () => {
    currentView = button.dataset.view;
    document.querySelectorAll(".view-button").forEach((item) => item.classList.toggle("active", item === button));
    if (currentPayload) renderGraph(currentPayload);
  });
});
document.getElementById("search").addEventListener("input", (event) => {
  if (!graph) return;
  const query = event.target.value.toLowerCase();
  graph.nodes().forEach((node) => node.toggleClass("faded", Boolean(query) && !JSON.stringify(node.data()).toLowerCase().includes(query)));
});
loadWorkflows().catch((error) => { document.getElementById("status").textContent = error.message; });
