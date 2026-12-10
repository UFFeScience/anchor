let graph;
let currentElements = [];
let currentPayload;
let currentView = "interaction";
let provRelationFilter = "all";
let queryCatalog = { queries: [] };
let currentProfile;
let queryOpen = false;
let screenMode = "visualization";
const STATIC_DEMO = globalThis.ANCHOR_STATIC_DEMO === true;
const STATIC_DATA_ROOT = globalThis.ANCHOR_STATIC_DATA_ROOT || "./data";

function staticResponse(payload, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() { return payload; },
    async text() { return typeof payload === "string" ? payload : JSON.stringify(payload); },
  };
}

async function staticFetch(path, options = {}) {
  const url = new URL(path, document.baseURI);
  const pathname = url.pathname;
  const method = String(options.method || "GET").toUpperCase();
  const readData = (name) => fetch(`${STATIC_DATA_ROOT}/${name}`);
  if (method === "GET" && pathname.endsWith("/api/workflows")) {
    return readData("workflows.json");
  }
  if (method === "GET" && pathname.endsWith("/api/query-catalog")) {
    return readData("query-catalog.json");
  }
  const graphMatch = pathname.match(/\/api\/workflows\/([^/]+)\/graph$/);
  if (method === "GET" && graphMatch) {
    return readData(`graphs/${encodeURIComponent(decodeURIComponent(graphMatch[1]))}.json`);
  }
  const profileMatch = pathname.match(/\/api\/workflows\/([^/]+)\/profile$/);
  if (method === "GET" && profileMatch) {
    return readData(`profiles/${encodeURIComponent(decodeURIComponent(profileMatch[1]))}.json`);
  }
  const queryMatch = pathname.match(/\/api\/queries\/([^/]+)$/);
  if (method === "POST" && queryMatch) {
    const body = options.body ? JSON.parse(options.body) : {};
    const scope = body.scope || "execution";
    const resultsResponse = await readData("query-results.json");
    if (!resultsResponse.ok) return resultsResponse;
    const results = await resultsResponse.json();
    const payload = results?.[decodeURIComponent(queryMatch[1])]?.[scope];
    return payload ? staticResponse(payload) : staticResponse({ detail: `No static result for ${queryMatch[1]} (${scope}).` }, 404);
  }
  return staticResponse({ detail: `Static demo does not expose ${method} ${pathname}.` }, 404);
}

function apiFetch(path, options = {}) {
  return STATIC_DEMO ? staticFetch(path, options) : fetch(path, options);
}

const colors = {
  workflow: "#c89d55",
  participant: "#86a9c7",
  task: "#6f98ba",
  interaction: "#f2b84b",
  intention: "#cf88a8",
  relation: "#7897bb",
  attribute: "#65b7ae",
  attribute_value: "#a995d1",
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

const referenceFields = {
  source_participant_id: ["source_participant", "participant"],
  target_participant_id: ["target_participant", "participant"],
  created_by_participant_id: ["created_by_participant", "participant"],
  assigned_to_participant_id: ["assigned_to_participant", "participant"],
  supervisor_id: ["supervisor", "participant"],
  owner_participant_id: ["owner_participant", "participant"],
  created_by_interaction_id: ["created_by_interaction", "interaction"],
  caused_by_interaction_id: ["caused_by_interaction", "interaction"],
  based_on_intention_id: ["based_on_intention", "intention"],
  related_task_exec_id: ["related_task", "task"],
  parent_task_exec_id: ["parent_task", "task"],
  workflow_exec_id: ["workflow_execution", "workflow"],
};

const identityFields = new Set([
  "id", "participant_id", "interaction_id", "intention_id", "task_id", "task_exec_id",
  "workflow_id", "workflow_exec_id", "capability_id", "relation_id", "attribute_id",
  "attribute_value_id", "source_participant_id", "target_participant_id", "created_by_participant_id",
  "assigned_to_participant_id", "supervisor_id", "owner_participant_id", "created_by_interaction_id",
  "caused_by_interaction_id", "based_on_intention_id", "related_task_exec_id", "parent_task_exec_id",
]);

function resolveReferences(data) {
  const nodes = currentPayload?.nodes || [];
  const idFieldByKind = {
    workflow: "workflow_exec_id",
    participant: "participant_id",
    interaction: "interaction_id",
    intention: "intention_id",
    task: "task_exec_id",
    relation: "relation_id",
    attribute: "attribute_id",
    attribute_value: "attribute_value_id",
  };
  const byKindAndId = new Map(
    nodes.map((node) => {
      const idField = idFieldByKind[node.data.kind];
      return [`${node.data.kind}:${idField ? node.data[idField] || "" : ""}`, node.data];
    }),
  );
  const result = { ...data };
  Object.entries(referenceFields).forEach(([field, [label, kind]]) => {
    const value = data[field];
    if (!value) return;
    const referenced = byKindAndId.get(`${kind}:${value}`);
    result[label] = referenced?.label || referenced?.name || value;
    delete result[field];
  });
  identityFields.forEach((field) => delete result[field]);
  return result;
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
  displayData = resolveReferences(displayData);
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
  const detailKind = currentView === "prov" ? (data.prov_type || data.kind) : data.kind;
  details.innerHTML = `<div class="detail-kind">${escapeHtml(detailKind)}</div><div class="detail-title">${escapeHtml(title)}</div><div class="detail-list">${rows}</div>`;
}

function escapeHtml(value) {
  return value.replace(/[&<>"']/g, (char) => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#039;"}[char]));
}

// Keep this projection aligned with anchor.prov.mapper.  In particular, a
// tool participant remains a PROV Entity in the existing Anchor mapping; the
// PROV view only changes the visual vocabulary, not the provenance semantics.
function provKind(data) {
  if (data.kind === "participant") return data.type === "tool" ? "entity" : "agent";
  if (["workflow", "task", "interaction"].includes(data.kind)) return "activity";
  return "entity";
}

// Relation names follow the existing Anchor→PROV projection. This is only a
// UI filter; it does not reinterpret or rewrite the stored provenance.
function provRelation(data) {
  const relationByKind = {
    workflow_participant: "prov:wasAssociatedWith",
    supervisor: "prov:actedOnBehalfOf",
    capability_agent: "prov:actedOnBehalfOf",
    capability_tool: "prov:wasAttributedTo",
    interaction_source: "prov:wasAssociatedWith",
    interaction_target: "prov:used",
    related_task: "prov:wasInformedBy",
    task_created_by: "prov:wasInformedBy",
    assigned_to: "prov:wasAssociatedWith",
    parent_task: "prov:wasInformedBy",
    caused_by: "prov:wasInformedBy",
    based_on: "prov:used",
    generates: "prov:wasGeneratedBy",
    root: "prov:wasGeneratedBy",
    task_input_relation: "prov:used",
    task_output_relation: "prov:wasGeneratedBy",
    relation_attribute: "anchor:metadata",
    attribute_value: "anchor:metadata",
  };
  return relationByKind[data.kind] || "anchor:metadata";
}

function updateLegend() {
  const anchorLegend = document.querySelector(".anchor-legend");
  const provLegend = document.querySelector(".prov-legend");
  // Use the native hidden property as well as a class so this remains correct
  // if a browser serves an older cached stylesheet during development.
  if (anchorLegend) {
    anchorLegend.hidden = currentView === "prov";
    anchorLegend.classList.toggle("is-hidden", currentView === "prov");
  }
  if (provLegend) {
    provLegend.hidden = currentView !== "prov";
    provLegend.classList.toggle("is-hidden", currentView !== "prov");
  }
  const heading = document.getElementById("model-heading");
  if (heading) heading.textContent = currentView === "prov" ? "W3C PROV" : "Model";
  [document.getElementById("prov-filter-label"), document.getElementById("prov-relation-filter")].forEach((element) => {
    if (!element) return;
    const hidden = currentView !== "prov" || screenMode !== "visualization";
    element.hidden = hidden;
    element.classList.toggle("is-hidden", hidden);
  });
}

function renderGraph(payload) {
  currentPayload = payload;
  const isProvView = currentView === "prov";
  const visibleNodeIds = new Set(
    payload.nodes
      .filter((node) => isProvView || currentView === "full" || (currentView === "interaction" ? isInteractionNode(node.data) : isHierarchyNode(node.data)))
      .map((node) => node.data.id),
  );
  let nodes = payload.nodes.filter((node) => visibleNodeIds.has(node.data.id));
  nodes.forEach((node) => {
    node.classes = isProvView ? `prov-${provKind(node.data)}` : "";
    if (isProvView) node.data.prov_type = `prov:${provKind(node.data)}`;
    else delete node.data.prov_type;
  });
  const edges = payload.edges.filter((edge) => {
    const data = edge.data;
    if (!visibleNodeIds.has(data.source) || !visibleNodeIds.has(data.target)) return false;
    edge.classes = isProvView ? "prov-relation" : "";
    if (isProvView) {
      edge.data.prov_relation = provRelation(data);
      return provRelationFilter === "all" || edge.data.prov_relation === provRelationFilter;
    }
    if (currentView === "full") return true;
    if (currentView === "interaction") {
    return ["workflow_participant", "supervisor", "interaction_source", "interaction_target", "related_task", "task_created_by", "assigned_to", "parent_task", "caused_by", "based_on", "generates", "root"].includes(data.kind);
    }
    return ["workflow_participant", "supervisor", "capability_agent", "capability_tool"].includes(data.kind);
  });
  if (isProvView && provRelationFilter !== "all") {
    const connectedNodeIds = new Set(edges.flatMap((edge) => [edge.data.source, edge.data.target]));
    nodes = nodes.filter((node) => connectedNodeIds.has(node.data.id));
  }
  currentElements = [...positionNodes(nodes), ...edges];
  graph?.destroy();
  graph = cytoscape({
    container: document.getElementById("cy"),
    elements: currentElements,
    layout: { name: "preset", fit: true, padding: 90 },
    style: [
      { selector: "node", style: { "background-color": (node) => node.data("kind") === "participant" ? participantColor(node.data("type")) : colors[node.data("kind")] || "#71829f", "label": "data(label)", "color": "#e9f4fb", "font-size": 10, "text-wrap": "wrap", "text-max-width": 140, "text-valign": "bottom", "text-margin-y": 10, "border-width": 1, "border-color": "#587089", "width": 32, "height": 32 } },
      { selector: "node[kind = 'workflow']", style: { "shape": "round-rectangle", "width": 52, "height": 36, "font-size": 12, "font-weight": "bold", "border-color": "#f0cf8a" } },
      { selector: "node[kind = 'participant']", style: { "shape": "pentagon", "width": 40, "height": 40 } },
      { selector: "node[kind = 'participant'][type = 'tool']", style: { "shape": "hexagon", "width": 36, "height": 36 } },
      { selector: "node[kind = 'participant'][type = 'user']", style: { "shape": "ellipse", "width": 36, "height": 36 } },
      { selector: "node[kind = 'participant'][type = 'system']", style: { "shape": "round-rectangle", "width": 36, "height": 30 } },
      { selector: "node[kind = 'task']", style: { "shape": "rectangle", "width": 38, "height": 32 } },
      { selector: "node[kind = 'interaction']", style: { "shape": "diamond", "background-color": "#f2b84b", "border-color": "#ffe2a2", "border-width": 2, "width": 46, "height": 46, "font-size": 12, "font-weight": "bold", "text-max-width": 150, "text-margin-y": 13, "opacity": 1 } },
      { selector: "node[kind = 'intention']", style: { "shape": "star", "width": 42, "height": 42 } },
      { selector: "node[kind = 'relation']", style: { "shape": "octagon", "width": 34, "height": 34, "font-size": 9 } },
      { selector: "node[kind = 'attribute']", style: { "shape": "ellipse", "width": 30, "height": 30, "font-size": 9 } },
      { selector: "node[kind = 'attribute_value']", style: { "shape": "round-rectangle", "width": 46, "height": 26, "font-size": 8, "text-max-width": 90 } },
      { selector: "node.prov-agent", style: { "shape": "pentagon", "background-color": "#6f9bc1", "width": 48, "height": 48, "border-color": "#c3ddf0", "border-width": 1.5, "font-size": 11 } },
      { selector: "node.prov-activity", style: { "shape": "rectangle", "background-color": "#d39b4d", "width": 58, "height": 38, "border-color": "#f5d18f", "border-width": 1.5, "font-size": 11 } },
      { selector: "node.prov-entity", style: { "shape": "ellipse", "background-color": "#69aea5", "width": 46, "height": 38, "border-color": "#b8e1d9", "border-width": 1.5, "font-size": 10 } },
      { selector: "node[type = 'system'], node[type = 'user']", style: { "opacity": .82 } },
      { selector: "edge", style: { "curve-style": "bezier", "line-color": "#697480", "target-arrow-color": "#a7b0b8", "target-arrow-shape": "triangle", "width": 1, "opacity": .72 } },
      { selector: "edge.prov-relation", style: { "line-color": "#88a0b6", "target-arrow-color": "#b9cbd8", "target-arrow-shape": "triangle", "width": 1.4, "opacity": .82, "label": "data(label)", "font-size": 8, "color": "#b9cbd8", "text-rotation": "autorotate", "text-background-color": "#071321", "text-background-opacity": .8, "text-background-padding": "2px" } },
      { selector: "edge[kind = 'supervisor'], edge[kind = 'workflow_participant']", style: { "line-color": "#7b8792", "target-arrow-color": "#c6ced5", "width": 1.8 } },
      { selector: "edge[kind = 'capability_agent']", style: { "line-color": "#a37fa0", "target-arrow-color": "#d4afcf", "line-style": "dashed", "width": 1.8 } },
      { selector: "edge[kind = 'capability_tool']", style: { "line-color": "#5f9382", "target-arrow-color": "#9bc2b0", "line-style": "dotted", "width": 1.8 } },
      { selector: "edge[kind = 'interaction_source'], edge[kind = 'interaction_target'], edge[kind = 'caused_by']", style: { "line-color": "#c9a65b", "target-arrow-color": "#d8bd7a", "width": 2, "opacity": .86 } },
      { selector: "edge[kind = 'related_task'], edge[kind = 'task_created_by'], edge[kind = 'assigned_to'], edge[kind = 'parent_task']", style: { "line-color": "#9e8762", "target-arrow-color": "#d7bf92", "width": 1.5 } },
      { selector: "edge[kind = 'task_input_relation'], edge[kind = 'task_output_relation']", style: { "line-color": "#8c98a7", "target-arrow-color": "#bdc5ce", "line-style": "dashed" } },
      { selector: "edge[kind = 'relation_attribute'], edge[kind = 'attribute_value']", style: { "line-color": "#789184", "target-arrow-color": "#a8c4b1", "line-style": "dotted", "opacity": .7 } },
      { selector: "edge[kind = 'caused_by']", style: { "line-style": "dashed" } },
      { selector: "edge[kind = 'generates']", style: { "line-color": "#d28aa9", "target-arrow-color": "#efb6cf", "width": 1.8 } },
      { selector: "edge[kind = 'based_on']", style: { "line-color": "#b7789a", "target-arrow-color": "#e2a8c2", "line-style": "dashed", "width": 1.8 } },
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
  if (currentView === "prov") {
    const positions = new Map();
    const lanes = { agent: 170, activity: 650, entity: 1130 };
    for (const kind of ["agent", "activity", "entity"]) {
      const lane = nodes.filter((node) => provKind(node.data) === kind);
      // PROV graphs often contain many entities. A fixed multi-column grid
      // keeps the three semantic lanes readable instead of collapsing the
      // complete graph into one very tall column.
      const columns = kind === "agent" ? 3 : 4;
      lane.forEach((node, index) => {
        const column = index % columns;
        const row = Math.floor(index / columns);
        positions.set(node.data.id, { x: lanes[kind] + column * 145, y: 95 + row * 116 });
      });
    }
    for (const node of nodes) node.position = positions.get(node.data.id) || { x: 590, y: 95 };
    return nodes;
  }
  if (currentView === "hierarchy") {
    const positions = new Map();
    const workflow = nodes.find((node) => node.data.kind === "workflow");
    if (workflow) positions.set(workflow.data.id, { x: 500, y: 70 });
    const agents = nodes.filter((node) => node.data.kind === "participant" && node.data.type === "agent");
    const tools = nodes.filter((node) => node.data.kind === "participant" && node.data.type === "tool");
    const placeColumn = (items, x) => {
      const columns = items.length > 8 ? 2 : 1;
      items.forEach((node, index) => {
        const column = index % columns;
        const row = Math.floor(index / columns);
        positions.set(node.data.id, { x: x + column * 170, y: 170 + row * 138 });
      });
    };
    placeColumn(agents, 330);
    placeColumn(tools, 720);
    for (const node of nodes) node.position = positions.get(node.data.id) || { x: 500, y: 70 };
    return nodes;
  }
  if (currentView === "interaction") {
    const positions = new Map();
    const workflow = nodes.find((node) => node.data.kind === "workflow");
    const interactions = nodes
      .filter((node) => node.data.kind === "interaction")
      .sort((left, right) => (left.data.sequence || 0) - (right.data.sequence || 0));
    if (workflow) positions.set(workflow.data.id, { x: 540, y: 55 });
    interactions.forEach((node, index) => positions.set(node.data.id, { x: 540, y: 135 + index * 142 }));

    const participantGroups = ["user", "system", "agent", "tool"];
    participantGroups.forEach((type, groupIndex) => {
      const group = nodes.filter((node) => node.data.kind === "participant" && node.data.type === type);
      const x = groupIndex < 2 ? 150 + groupIndex * 130 : 900 + (groupIndex - 2) * 130;
      group.forEach((node, index) => positions.set(node.data.id, { x, y: 125 + index * 126 }));
    });
    nodes.filter((node) => node.data.kind === "task").forEach((node, index) => {
      positions.set(node.data.id, { x: 1100, y: 135 + index * 142 });
    });
    nodes.filter((node) => node.data.kind === "intention").forEach((node, index) => {
      positions.set(node.data.id, { x: 150, y: 135 + index * 142 });
    });
    for (const node of nodes) node.position = positions.get(node.data.id) || { x: 540, y: 55 };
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
    const rowGap = ["interaction", "attribute", "attribute_value"].includes(kind) ? 132 : 142;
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
  if (type === "agent") return "#86a9c7";
  if (type === "tool") return "#65b7ae";
  if (type === "user") return "#a0b5cf";
  if (type === "system") return "#718db1";
  return "#7897bb";
}

function selectedQueryEntry() {
  const queryId = document.getElementById("query-select")?.value;
  return queryCatalog.queries.find((query) => query.id === queryId);
}

const queryScopeLabels = {
  execution: "This execution",
  workflow: "All executions of this workflow",
  database: "Entire provenance database",
};

function queryScopeInfo(entry) {
  const raw = entry?.scope;
  if (raw && typeof raw === "object") {
    return {
      default: raw.default || "execution",
      allowed: raw.allowed || [raw.default || "execution"],
    };
  }
  if (raw === "workflow-or-experiment") return { default: "workflow", allowed: ["execution", "workflow", "database"] };
  return { default: "execution", allowed: ["execution", "workflow", "database"] };
}

function setQueryStatus(message, isError = false) {
  const status = document.getElementById("query-status");
  status.textContent = message || "";
  status.classList.toggle("error", isError);
}

function renderWorkflowProfile(profile) {
  currentProfile = profile;
  const panel = document.getElementById("workflow-profile");
  const title = document.getElementById("profile-title");
  const description = document.getElementById("profile-description");
  const highlights = document.getElementById("profile-highlights");
  const links = document.getElementById("profile-links");
  const context = document.getElementById("query-context-label");
  if (!profile) {
    panel.classList.add("is-hidden");
    context.textContent = "Select a workflow to explore its provenance.";
    return;
  }
  panel.classList.remove("is-hidden");
  title.textContent = profile.title || `Run ${String(profile.workflow_exec_id || "").slice(0, 8)}`;
  description.textContent = profile.description || profile.goal || "";
  highlights.innerHTML = "";
  (profile.highlights || []).forEach((highlight) => {
    const item = document.createElement("li");
    item.textContent = String(highlight);
    highlights.appendChild(item);
  });
  links.innerHTML = "";
  Object.entries(profile.links || {}).forEach(([label, href]) => {
    if (!/^https?:\/\//i.test(String(href))) return;
    const link = document.createElement("a");
    link.href = href;
    link.target = "_blank";
    link.rel = "noreferrer";
    link.textContent = label;
    links.appendChild(link);
  });
  const runId = profile.workflow_exec_id ? String(profile.workflow_exec_id).slice(0, 8) : "selected";
  context.textContent = `Execution context · Run ${runId} · ${profile.status || "status unavailable"}`;
}

function renderQueryParameters(entry) {
  const container = document.getElementById("query-parameters");
  container.innerHTML = "";
  (entry?.parameters || []).forEach((parameter) => {
    const name = parameter.name;
    if (!name) return;
    // These two parameters are controlled by the query-level scope selector,
    // rather than exposed as raw identifiers to the user.
    if (["workflow_exec_id", "workflow_id"].includes(name)) return;
    const wrapper = document.createElement("div");
    wrapper.className = "query-parameter";
    const label = document.createElement("label");
    label.textContent = name === "workflow_exec_id" ? "Execution scope" : name;
    wrapper.appendChild(label);
    let control;
    if (name === "failed_task_exec_id") {
      control = document.createElement("select");
      const anyOption = document.createElement("option");
      anyOption.value = "__all__";
      anyOption.textContent = "All failed tasks";
      control.appendChild(anyOption);
      (currentPayload?.nodes || [])
        .filter((node) => node.data.kind === "task" && node.data.status === "failed")
        .forEach((node) => {
          const option = document.createElement("option");
          option.value = node.data.task_exec_id || node.data.id.replace(/^task:/, "");
          option.textContent = node.data.label || option.value;
          control.appendChild(option);
        });
    } else {
      control = document.createElement("input");
      control.type = "text";
      control.placeholder = parameter.default ?? "Optional";
      control.value = parameter.default ?? "";
    }
    control.className = "query-parameter-control";
    control.dataset.parameter = name;
    wrapper.appendChild(control);
    container.appendChild(wrapper);
  });
}

function currentWorkflowLabel() {
  const select = document.getElementById("workflow-select");
  return select.selectedOptions?.[0]?.textContent || "Selected execution";
}

function renderQueryScope(entry) {
  const scopeSelect = document.getElementById("query-scope-select");
  const scopeSummary = document.getElementById("query-scope-summary");
  const info = queryScopeInfo(entry);
  scopeSelect.innerHTML = "";
  info.allowed.forEach((scope) => {
    const option = document.createElement("option");
    option.value = scope;
    option.textContent = queryScopeLabels[scope] || scope;
    scopeSelect.appendChild(option);
  });
  scopeSelect.value = info.default;
  scopeSelect.disabled = !entry || info.allowed.length < 2;
  scopeSummary.textContent = entry ? `Default scope · ${queryScopeLabels[info.default] || info.default}` : "";
}

function renderQueryCatalog() {
  const select = document.getElementById("query-select");
  const runButton = document.getElementById("query-run");
  const allowed = currentProfile?.query_ids;
  const queries = (queryCatalog.queries || []).filter((query) => !allowed || allowed.includes(query.id));
  select.innerHTML = "";
  if (!queries.length) {
    select.disabled = true;
    runButton.disabled = true;
    document.getElementById("query-scope-select").disabled = true;
    document.getElementById("query-scope-select").innerHTML = "";
    select.innerHTML = "<option value=\"\">No registered queries</option>";
    document.getElementById("query-description").textContent = "No query pack is configured for this UI.";
    document.getElementById("query-scope-summary").textContent = "";
    document.getElementById("query-parameters").innerHTML = "";
    return;
  }
  queries.forEach((query) => {
    const option = document.createElement("option");
    option.value = query.id;
    option.textContent = `${query.id} · ${query.title}`;
    select.appendChild(option);
  });
  select.disabled = false;
  runButton.disabled = false;
  updateSelectedQuery();
}

function updateSelectedQuery() {
  const entry = selectedQueryEntry();
  document.getElementById("query-description").textContent = entry?.description || "";
  renderQueryScope(entry);
  renderQueryParameters(entry);
  setQueryStatus("");
  document.getElementById("query-result-meta").textContent = "";
  document.getElementById("query-results").innerHTML = "";
}

function collectQueryParameters() {
  const parameters = {};
  document.querySelectorAll(".query-parameter-control").forEach((control) => {
    const value = control.value;
    parameters[control.dataset.parameter] = value === "" || value === "__all__" ? null : value;
  });
  return parameters;
}

function renderQueryResults(payload) {
  const table = document.getElementById("query-results");
  table.innerHTML = "";
  const header = document.createElement("tr");
  (payload.columns || []).forEach((column) => {
    const cell = document.createElement("th");
    cell.textContent = column;
    header.appendChild(cell);
  });
  if (payload.columns?.length) {
    const thead = document.createElement("thead");
    thead.appendChild(header);
    table.appendChild(thead);
  }
  const body = document.createElement("tbody");
  (payload.rows || []).forEach((row) => {
    const line = document.createElement("tr");
    (payload.columns || []).forEach((column) => {
      const cell = document.createElement("td");
      cell.textContent = formatValue(row[column]);
      line.appendChild(cell);
    });
    body.appendChild(line);
  });
  table.appendChild(body);
  const suffix = payload.truncated ? " · result truncated" : "";
  const scope = payload.scope?.type ? ` · scope: ${queryScopeLabels[payload.scope.type] || payload.scope.type}` : "";
  document.getElementById("query-result-meta").textContent = `${payload.row_count || 0} rows${scope}${suffix}`;
}

async function loadQueryCatalog() {
  const response = await apiFetch("/api/query-catalog");
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || `Query catalog returned HTTP ${response.status}`);
  queryCatalog = payload;
  renderQueryCatalog();
}

async function loadWorkflowProfile(workflowId) {
  if (!workflowId) {
    renderWorkflowProfile(null);
    return;
  }
  const response = await apiFetch(`/api/workflows/${encodeURIComponent(workflowId)}/profile`);
  if (!response.ok) {
    renderWorkflowProfile(null);
    return;
  }
  renderWorkflowProfile(await response.json());
  renderQueryCatalog();
}

async function runSelectedQuery() {
  const entry = selectedQueryEntry();
  if (!entry) return;
  const button = document.getElementById("query-run");
  button.disabled = true;
  setQueryStatus("Running query…");
  try {
    const response = await apiFetch(`/api/queries/${encodeURIComponent(entry.id)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scope: document.getElementById("query-scope-select").value,
        workflow_exec_id: document.getElementById("query-workflow-select").value || null,
        parameters: collectQueryParameters(),
      }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || `Query returned HTTP ${response.status}`);
    renderQueryResults(payload);
    setQueryStatus("Query completed.");
  } catch (error) {
    setQueryStatus(error.message, true);
    document.getElementById("query-result-meta").textContent = "";
    document.getElementById("query-results").innerHTML = "";
  } finally {
    button.disabled = false;
  }
}

async function loadWorkflows() {
  const response = await apiFetch("/api/workflows");
  const payload = await response.json();
  if (!response.ok) {
    const detail = payload.detail || `API returned HTTP ${response.status}`;
    document.getElementById("status").textContent = detail;
    document.getElementById("summary").textContent = "No provenance database loaded.";
    return;
  }
  const select = document.getElementById("workflow-select");
  select.innerHTML = "";
  const querySelect = document.getElementById("query-workflow-select");
  querySelect.innerHTML = "";
  payload.workflows.forEach((workflow) => {
    const option = document.createElement("option");
    option.value = workflow.workflow_exec_id;
    option.textContent = `${workflow.status} · Run ${workflow.workflow_exec_id.slice(0, 8)}`;
    option.title = workflow.goal || workflow.workflow_exec_id;
    select.appendChild(option);
    const queryOption = option.cloneNode(true);
    querySelect.appendChild(queryOption);
  });
  if (payload.workflows.length) {
    querySelect.value = payload.workflows[0].workflow_exec_id;
    await loadGraph(payload.workflows[0].workflow_exec_id);
    await loadWorkflowProfile(payload.workflows[0].workflow_exec_id);
  }
  else document.getElementById("status").textContent = "No workflow executions found.";
}

async function loadGraph(workflowId) {
  document.getElementById("status").textContent = "Loading graph…";
  const response = await apiFetch(`/api/workflows/${encodeURIComponent(workflowId)}/graph`);
  if (!response.ok) {
    let message = await response.text();
    try { message = JSON.parse(message).detail || message; } catch (_) { /* keep response text */ }
    document.getElementById("status").textContent = message;
    return;
  }
  renderGraph(await response.json());
}

document.getElementById("workflow-select").addEventListener("change", async (event) => {
  document.getElementById("query-workflow-select").value = event.target.value;
  await loadGraph(event.target.value);
  await loadWorkflowProfile(event.target.value);
});
document.getElementById("query-workflow-select").addEventListener("change", async (event) => {
  document.getElementById("workflow-select").value = event.target.value;
  await loadWorkflowProfile(event.target.value);
});
document.getElementById("fit-button").addEventListener("click", () => graph?.fit(undefined, 50));

function setScreenMode(mode) {
  screenMode = mode === "queries" ? "queries" : "visualization";
  queryOpen = screenMode === "queries";
  document.body.classList.toggle("queries-screen", queryOpen);
  document.getElementById("visualization-controls").classList.toggle("is-hidden", queryOpen);
  document.getElementById("query-panel").classList.toggle("is-hidden", !queryOpen);
  document.getElementById("screen-select").value = screenMode;
  updateLegend();
}

function openQueryPanel() {
  setScreenMode("queries");
}

function closeQueryPanel() {
  setScreenMode("visualization");
}

function setView(view) {
  setScreenMode("visualization");
  currentView = view;
  document.getElementById("view-select").value = view;
  updateLegend();
  if (currentPayload) renderGraph(currentPayload);
}

document.getElementById("screen-select").addEventListener("change", (event) => {
  if (event.target.value === "queries") openQueryPanel();
  else closeQueryPanel();
});
document.getElementById("view-select").addEventListener("change", (event) => setView(event.target.value));
document.getElementById("query-close").addEventListener("click", closeQueryPanel);
document.getElementById("query-select").addEventListener("change", updateSelectedQuery);
document.getElementById("query-scope-select").addEventListener("change", () => {
  const entry = selectedQueryEntry();
  const scope = document.getElementById("query-scope-select").value;
  document.getElementById("query-scope-summary").textContent = entry
    ? `Selected scope · ${queryScopeLabels[scope] || scope}`
    : "";
});
document.getElementById("query-run").addEventListener("click", runSelectedQuery);
document.getElementById("prov-relation-filter").addEventListener("change", (event) => {
  provRelationFilter = event.target.value;
  if (currentPayload && currentView === "prov") renderGraph(currentPayload);
});
document.getElementById("search").addEventListener("input", (event) => {
  if (!graph) return;
  const query = event.target.value.toLowerCase();
  graph.nodes().forEach((node) => node.toggleClass("faded", Boolean(query) && !JSON.stringify(node.data()).toLowerCase().includes(query)));
});
Promise.all([loadQueryCatalog(), loadWorkflows()]).catch((error) => {
  document.getElementById("status").textContent = error.message;
});
updateLegend();
