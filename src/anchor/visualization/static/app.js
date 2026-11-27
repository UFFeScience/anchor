let graph;
let currentElements = [];
let currentPayload;
let currentView = "full";

const colors = {
  workflow: "#f2b84b",
  entity: "#9b8afb",
  task: "#f2b84b",
  interaction: "#7d8da8",
  intention: "#ef8cae",
};

function formatValue(value) {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "object") return JSON.stringify(value, null, 2);
  return String(value);
}

function showDetails(data) {
  const details = document.getElementById("details");
  const title = data.label || data.id;
  const rows = Object.entries(data)
    .filter(([key]) => !["id", "kind", "label"].includes(key))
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
      .filter((node) => currentView === "full" || isHierarchyNode(node.data))
      .map((node) => node.data.id),
  );
  const nodes = payload.nodes.filter((node) => visibleNodeIds.has(node.data.id));
  const edges = payload.edges.filter((edge) => {
    const data = edge.data;
    if (!visibleNodeIds.has(data.source) || !visibleNodeIds.has(data.target)) return false;
    if (currentView === "full") return true;
    return ["workflow_agent", "supervisor", "created_by", "parent_task"].includes(data.kind);
  });
  currentElements = [...positionNodes(nodes), ...edges];
  graph?.destroy();
  graph = cytoscape({
    container: document.getElementById("cy"),
    elements: currentElements,
    layout: { name: "preset", fit: true, padding: 90 },
    style: [
      { selector: "node", style: { "background-color": (node) => node.data("kind") === "entity" ? entityColor(node.data("type")) : colors[node.data("kind")] || "#7d8da8", "label": "data(label)", "color": "#e7edf7", "font-size": 10, "text-wrap": "wrap", "text-max-width": 100, "text-valign": "bottom", "text-margin-y": 9, "border-width": 1, "border-color": "#53637d", "width": 30, "height": 30 } },
      { selector: "node[kind = 'workflow']", style: { "shape": "round-rectangle", "width": 52, "height": 36, "font-size": 12, "font-weight": "bold", "border-color": "#f2b84b" } },
      { selector: "node[kind = 'entity']", style: { "shape": "pentagon", "width": 38, "height": 38 } },
      { selector: "node[kind = 'task']", style: { "shape": "rectangle", "width": 38, "height": 32 } },
      { selector: "node[kind = 'interaction']", style: { "shape": "diamond", "width": 22, "height": 22, "font-size": 9, "text-max-width": 70, "opacity": .82 } },
      { selector: "node[kind = 'intention']", style: { "shape": "star", "width": 42, "height": 42 } },
      { selector: "node[type = 'system'], node[type = 'user']", style: { "opacity": .5 } },
      { selector: "edge", style: { "curve-style": "bezier", "line-color": "#3a4964", "target-arrow-color": "#71819d", "target-arrow-shape": "triangle", "width": 1, "opacity": .65 } },
      { selector: "edge[kind = 'supervisor'], edge[kind = 'workflow_agent']", style: { "line-color": "#6f5bb8", "target-arrow-color": "#9b8afb", "width": 1.5 } },
      { selector: "edge[kind = 'parent_task']", style: { "line-color": "#b28735", "target-arrow-color": "#f2b84b", "width": 1.5 } },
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
  const laneOrder = currentView === "hierarchy"
    ? ["workflow", "entity", "task", "intention"]
    : ["workflow", "entity", "task", "interaction", "intention"];
  const laneX = Object.fromEntries(laneOrder.map((kind, index) => [kind, 150 + index * 270]));
  const grouped = new Map(laneOrder.map((kind) => [kind, []]));
  nodes.forEach((node) => grouped.get(node.data.kind)?.push(node));
  const positions = new Map();
  for (const kind of laneOrder) {
    const lane = grouped.get(kind) || [];
    const columns = lane.length > 10 ? 2 : 1;
    const rowGap = kind === "interaction" ? 92 : 120;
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
    if (node.data.kind === "workflow") position.y = maxY / 2;
    node.position = position;
  }
  return nodes;
}

function isHierarchyNode(data) {
  if (data.kind === "workflow" || data.kind === "task" || data.kind === "intention") return true;
  if (data.kind !== "entity") return false;
  return ["agent", "tool"].includes(data.type);
}

function entityColor(type) {
  if (type === "agent") return "#9b8afb";
  if (type === "tool") return "#55d6d2";
  if (type === "user") return "#7d8da8";
  return "#63718a";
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
