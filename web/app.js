const STATUS_LABEL = {
  PLANNING: "规划中",
  PENDING: "等待",
  RUNNING: "执行中",
  WAITING_APPROVAL: "待审批",
  COMPLETED: "完成",
  FAILED: "失败",
  BUDGET_EXCEEDED: "超出预算",
  CANCELLED: "已取消",
};

const AGENT_LABEL = {
  researcher: "研究",
  analyst: "分析",
  writer: "写作",
};

const TERMINAL = new Set(["COMPLETED", "FAILED"]);

let currentId = null;
let openToken = 0;
let workflow = null;
let tasks = [];
let nodeStates = {};
let selectedNode = null;
let stepToken = 0;
let cost = null;
let trace = null;
let eventSource = null;
let pollTimer = null;
let approvalKey = "";
let recentItems = null;

const recentEl = document.getElementById("recent");
const approvalsEl = document.getElementById("approvals");
const emptyEl = document.getElementById("empty");
const workflowEl = document.getElementById("workflow");
const formError = document.getElementById("form-error");
const stageError = document.getElementById("stage-error");
const metricsError = document.getElementById("metrics-error");

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

function clip(value, max) {
  const text = String(value ?? "");
  if (text.length <= max) return text;
  return text.slice(0, max) + "…";
}

function statusLabel(status) {
  if (!status) return "未开始";
  return STATUS_LABEL[status] || status;
}

function statusClass(status) {
  if (status === "RUNNING") return "is-run";
  if (status === "WAITING_APPROVAL") return "is-wait";
  if (status === "COMPLETED") return "is-ok";
  if (status === "FAILED" || status === "BUDGET_EXCEEDED" || status === "CANCELLED") return "is-bad";
  return "";
}

function money(value) {
  if (value === null || value === undefined || value === "") return "不限";
  const number = Number(value);
  if (Number.isNaN(number)) return "不限";
  return "$" + number.toFixed(4);
}

function duration(ms) {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1000) return ms + " ms";
  return (ms / 1000).toFixed(1) + " s";
}

function isTerminal(status) {
  return TERMINAL.has(status);
}

function errorText(status, data) {
  const detail = data && data.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => item.msg || "请求无效").join("；");
  }
  if (status === 404) return "没有找到";
  return "请求失败";
}

async function api(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch (_error) {
    throw new Error("网络请求失败");
  }
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (_error) {
      data = null;
    }
  }
  if (!response.ok) {
    const error = new Error(errorText(response.status, data));
    error.status = response.status;
    throw error;
  }
  return data;
}

function setQuery(id) {
  const url = new URL(location.href);
  if (id) url.searchParams.set("id", id);
  else url.searchParams.delete("id");
  history.replaceState({}, "", url);
}

function showError(el, message) {
  if (!message) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.hidden = false;
  el.textContent = message;
}

function latestTask(nodeId) {
  let found = null;
  for (const task of tasks) {
    if (task.node_id === nodeId) found = task;
  }
  return found;
}

function seedNodeStates(rows) {
  nodeStates = {};
  for (const task of rows) {
    if (!task.node_id) continue;
    const previous = nodeStates[task.node_id];
    nodeStates[task.node_id] = {
      type: "node_state",
      node_id: task.node_id,
      status: task.status,
      attempt: (previous ? previous.attempt : 0) + 1,
      answer: task.answer,
      task_id: task.id,
    };
  }
}

function nodeStatus(nodeId) {
  return (nodeStates[nodeId] && nodeStates[nodeId].status) || null;
}

function layersOf(nodes) {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const memo = new Map();

  function depth(id, stack) {
    if (memo.has(id)) return memo.get(id);
    if (stack.has(id)) return 0;
    stack.add(id);
    const deps = (byId.get(id) && byId.get(id).depends_on) || [];
    let level = 0;
    for (const dep of deps) {
      if (byId.has(dep)) level = Math.max(level, depth(dep, stack) + 1);
    }
    stack.delete(id);
    memo.set(id, level);
    return level;
  }

  const groups = [];
  const ordered = [...nodes].sort((a, b) => String(a.id).localeCompare(String(b.id)));
  for (const node of ordered) {
    const level = depth(node.id, new Set());
    while (groups.length <= level) groups.push([]);
    groups[level].push(node);
  }
  return groups;
}

function closeStream() {
  if (eventSource) {
    eventSource.onerror = null;
    eventSource.close();
    eventSource = null;
  }
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function renderRecent(items) {
  recentItems = items;
  if (!items.length) {
    recentEl.innerHTML = '<p class="muted">还没有目标</p>';
    return;
  }
  recentEl.innerHTML = items.map((item) => `
    <button type="button" class="recent-item${item.id === currentId ? " is-current" : ""}" data-id="${esc(item.id)}">
      <span class="goal-clip" title="${esc(item.goal)}">${esc(clip(item.goal, 28))}</span>
      <span class="pill ${statusClass(item.status)}">${esc(statusLabel(item.status))}</span>
    </button>
  `).join("");
}

function renderApprovals(items) {
  if (!items.length) {
    approvalsEl.innerHTML = '<p class="muted">没有待审批的步骤</p>';
    return;
  }
  approvalsEl.innerHTML = items.map((item) => `
    <article class="approval" data-approval="${esc(item.id)}">
      <strong>${esc(item.node_id || "节点")}</strong>
      <span class="pill is-wait">待审批</span>
      <p>${esc(item.reason || "需要人工确认")}</p>
      <p class="muted">${esc(clip(item.question, 180))}</p>
      <button type="button" class="linkish" data-open-workflow="${esc(item.workflow_id || "")}">打开这条流程</button>
      <input type="text" placeholder="意见（可空）" aria-label="审批意见">
      <div class="row-actions">
        <button type="button" class="ok" data-decide="yes">批准</button>
        <button type="button" class="danger" data-decide="no">拒绝</button>
      </div>
      <p class="form-error" data-approval-error hidden></p>
    </article>
  `).join("");
}

function renderHead() {
  document.getElementById("wf-id").textContent = workflow.id;
  document.getElementById("wf-goal").textContent = workflow.goal || "";
  const pill = document.getElementById("wf-status");
  pill.textContent = statusLabel(workflow.status);
  pill.className = "pill " + statusClass(workflow.status);
}

function renderMetrics() {
  const budget = money(workflow.budget_usd);
  const spent = cost ? money(cost.cost_usd) : "尚未统计";
  const tokens = cost
    ? `入 ${cost.input_tokens} / 出 ${cost.output_tokens}`
    : "";
  document.getElementById("metrics").innerHTML = `
    <span>预算 ${esc(budget)}</span>
    <span>已花费 ${esc(spent)}</span>
    <span>${esc(tokens)}</span>
    <button type="button" class="ghost" data-action="refresh-cost">刷新花费</button>
  `;
}

function renderTrace() {
  const body = document.getElementById("trace-body");
  const panel = document.getElementById("trace-panel");
  if (!trace) {
    body.textContent = "结束后会显示关键路径，也可以提前刷新花费。";
    return;
  }
  const path = (trace.critical_path || []).join(" → ");
  const slow = trace.slowest_node
    ? `${trace.slowest_node.node_id} · ${duration(trace.slowest_node.duration_ms)}`
    : "—";
  body.innerHTML = `
    <p>${path ? esc(path) : "还没有关键路径"} · ${esc(duration(trace.critical_path_ms))}</p>
    <p class="muted">最慢节点 ${esc(slow)}</p>
  `;
  panel.open = true;
}

function renderFinal() {
  const panel = document.getElementById("final-panel");
  const output = workflow.final_output;
  if (!output) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  document.getElementById("final-output").textContent = output;
}

function renderDag() {
  const board = document.getElementById("dag-board");
  const nodes = (workflow.dag && workflow.dag.nodes) || [];
  if (!nodes.length) {
    board.innerHTML = '<p class="muted">没有节点</p>';
    return;
  }
  const critical = new Set((trace && trace.critical_path) || []);
  const columns = layersOf(nodes).map((group) => {
    const cards = group.map((node) => {
      const state = nodeStates[node.id];
      const status = state ? state.status : null;
      const attempt = state && state.attempt > 1 ? ` · 第 ${state.attempt} 次` : "";
      const selected = node.id === selectedNode ? " is-selected" : "";
      const onPath = critical.has(node.id) ? " is-critical" : "";
      const approval = node.requires_approval ? '<span class="tag">需审批</span>' : "<span></span>";
      return `
        <button type="button" class="node${selected}${onPath}" data-node="${esc(node.id)}">
          <p class="node-id">${esc(node.id)}</p>
          <p>${esc(clip(node.description || "", 72))}</p>
          <div class="node-meta">
            <span class="pill ${statusClass(status)}">${esc(statusLabel(status))}${esc(attempt)}</span>
            ${approval}
          </div>
          <p>${esc(AGENT_LABEL[node.agent_type] || node.agent_type || "")}</p>
        </button>
      `;
    }).join("");
    return `<div class="dag-col">${cards}</div>`;
  }).join("");

  board.innerHTML = `<svg class="dag-edges" id="dag-edges" aria-hidden="true"></svg><div class="dag-columns">${columns}</div>`;
  requestAnimationFrame(() => drawEdges(nodes));
}

function drawEdges(nodes) {
  const board = document.getElementById("dag-board");
  const svg = document.getElementById("dag-edges");
  if (!board || !svg) return;
  // 没有布局接口时不画箭头，节点卡片仍然在。
  if (typeof board.getBoundingClientRect !== "function") return;
  const width = board.scrollWidth;
  const height = board.scrollHeight;
  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(height));
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  const origin = board.getBoundingClientRect();
  const pos = {};
  board.querySelectorAll("[data-node]").forEach((el) => {
    const rect = el.getBoundingClientRect();
    pos[el.dataset.node] = {
      x: rect.left - origin.left + board.scrollLeft,
      y: rect.top - origin.top + board.scrollTop,
      w: rect.width,
      h: rect.height,
    };
  });

  const paths = [];
  for (const node of nodes) {
    const target = pos[node.id];
    if (!target) continue;
    for (const dep of node.depends_on || []) {
      const source = pos[dep];
      if (!source) continue;
      const x1 = source.x + source.w;
      const y1 = source.y + source.h / 2;
      const x2 = target.x;
      const y2 = target.y + target.h / 2;
      const mid = (x1 + x2) / 2;
      paths.push(`<path d="M ${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}" fill="none" stroke="#c4bdb0" stroke-width="1.5" marker-end="url(#arrow)"/>`);
    }
  }
  svg.innerHTML = `
    <defs>
      <marker id="arrow" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto">
        <path d="M0,0 L6,3 L0,6 Z" fill="#c4bdb0"></path>
      </marker>
    </defs>
    ${paths.join("")}
  `;
}

function renderWorkflow() {
  emptyEl.hidden = true;
  workflowEl.hidden = false;
  showError(stageError, "");
  renderHead();
  renderMetrics();
  renderDag();
  renderFinal();
  renderTrace();
  if (recentItems) renderRecent(recentItems);
}

function applyDetail(data) {
  workflow = data.workflow;
  tasks = data.tasks || [];
  seedNodeStates(tasks);
  renderWorkflow();
}

async function loadRecent() {
  try {
    const data = await api("/workflows?limit=20");
    renderRecent(data.workflows || []);
  } catch (error) {
    recentEl.innerHTML = `<p class="form-error">${esc(error.message)}</p>`;
  }
}

async function loadApprovals() {
  try {
    const data = await api("/approvals/pending");
    const items = data.approvals || [];
    const key = JSON.stringify(items.map((item) => item.id));
    if (key === approvalKey && approvalsEl.childElementCount) return;
    approvalKey = key;
    renderApprovals(items);
  } catch (error) {
    approvalsEl.innerHTML = `<p class="form-error">${esc(error.message || "审批列表暂时不可用")}</p>`;
  }
}

async function loadCostTrace() {
  const token = openToken;
  const id = currentId;
  if (!id) return;
  showError(metricsError, "");
  try {
    const [costData, traceData] = await Promise.all([
      api(`/workflows/${encodeURIComponent(id)}/cost`),
      api(`/workflows/${encodeURIComponent(id)}/trace`),
    ]);
    if (token !== openToken) return;
    cost = costData;
    trace = traceData;
    renderMetrics();
    renderTrace();
    renderDag();
  } catch (error) {
    if (token !== openToken) return;
    showError(metricsError, error.message);
  }
}

async function refreshDetail(id) {
  return api(`/workflows/${encodeURIComponent(id)}`);
}

function startPoll() {
  if (pollTimer || !currentId || (workflow && isTerminal(workflow.status))) return;
  const token = openToken;
  pollTimer = setInterval(async () => {
    const id = currentId;
    if (!id || token !== openToken) return;
    try {
      const data = await refreshDetail(id);
      if (token !== openToken) return;
      applyDetail(data);
      if (selectedNode) fillNode(selectedNode);
      if (isTerminal(workflow.status)) {
        closeStream();
        await loadCostTrace();
      }
    } catch (_error) {
      // 轮询失败就等下一次，不把页面刷成错误态。
    }
  }, 2000);
}

function subscribe(id) {
  closeStream();
  if (workflow && isTerminal(workflow.status)) return;
  const token = openToken;
  const source = new EventSource(`/workflows/${encodeURIComponent(id)}/events`);
  eventSource = source;
  let closedByUs = false;

  function take(event) {
    if (token !== openToken) return;
    let data;
    try {
      data = JSON.parse(event.data);
    } catch (_error) {
      return;
    }
    // workflow_state / node_state 是幂等状态：后来的覆盖前面的，重复事件再写一次即可。
    if (event.type === "workflow_state" || data.type === "workflow_state") {
      const wasTerminal = workflow && isTerminal(workflow.status);
      workflow.status = data.status || workflow.status;
      if (data.goal) workflow.goal = data.goal;
      renderHead();
      if (isTerminal(workflow.status)) {
        closedByUs = true;
        source.close();
        if (!wasTerminal) {
          refreshDetail(id).then((detail) => {
            if (token !== openToken) return;
            applyDetail(detail);
            return loadCostTrace();
          }).catch(() => {});
        }
      }
      return;
    }
    if ((event.type === "node_state" || data.type === "node_state") && data.node_id) {
      const previous = nodeStates[data.node_id] || {};
      nodeStates[data.node_id] = { ...previous, ...data, task_id: previous.task_id };
      renderDag();
      if (selectedNode === data.node_id && previous.status !== data.status) {
        refreshDetail(id).then((detail) => {
          if (token !== openToken) return;
          applyDetail(detail);
          fillNode(data.node_id);
        }).catch(() => {
          if (token === openToken) fillNode(data.node_id);
        });
      }
    }
  }

  source.addEventListener("workflow_state", take);
  source.addEventListener("node_state", take);
  source.onerror = () => {
    if (closedByUs || token !== openToken) return;
    if (workflow && isTerminal(workflow.status)) {
      closedByUs = true;
      source.close();
      return;
    }
    closedByUs = true;
    source.onerror = null;
    source.close();
    if (eventSource === source) eventSource = null;
    startPoll();
  };
}

async function openWorkflow(id) {
  if (!id) return;
  const token = ++openToken;
  currentId = id;
  setQuery(id);
  closeStream();
  selectedNode = null;
  cost = null;
  trace = null;
  showError(stageError, "");
  showError(metricsError, "");
  try {
    const data = await refreshDetail(id);
    if (token !== openToken) return;
    applyDetail(data);
    document.getElementById("node-panel").hidden = true;
    if (isTerminal(workflow.status)) await loadCostTrace();
    else subscribe(id);
    await loadRecent();
  } catch (error) {
    if (token !== openToken) return;
    workflowEl.hidden = true;
    emptyEl.hidden = false;
    showError(stageError, error.status === 404 ? "这条记录不存在" : error.message);
  }
}

function fillNode(nodeId) {
  const token = ++stepToken;
  const nodes = (workflow.dag && workflow.dag.nodes) || [];
  const node = nodes.find((item) => item.id === nodeId);
  const panel = document.getElementById("node-panel");
  panel.hidden = false;
  const task = latestTask(nodeId);
  const state = nodeStates[nodeId];
  const status = (state && state.status) || (task && task.status);
  const answer = state && state.answer !== undefined && state.answer !== null
    ? state.answer
    : (task && task.answer);
  panel.innerHTML = `
    <h3>${esc(nodeId)}</h3>
    <p><span class="pill ${statusClass(status)}">${esc(statusLabel(status))}</span></p>
    <p>${esc((node && node.description) || (task && task.question) || "")}</p>
    <pre class="answer">${esc(answer || "还没有产出")}</pre>
    <div id="steps"><p class="muted">正在读取步骤…</p></div>
  `;
  if (!task) {
    document.getElementById("steps").innerHTML = '<p class="muted">这一步还没开始</p>';
    return;
  }
  api(`/tasks/${encodeURIComponent(task.id)}`).then((data) => {
    if (token !== stepToken) return;
    const steps = (data && data.steps) || [];
    const host = document.getElementById("steps");
    if (!host) return;
    if (!steps.length) {
      host.innerHTML = '<p class="muted">还没有步骤</p>';
      return;
    }
    host.innerHTML = steps.map((step) => `
      <div class="step">
        <strong>#${esc(step.iteration)}</strong>
        <span class="muted">${esc(step.type || "")}</span>
        <span>${esc(step.tool_name || "")}</span>
        <p class="muted">${esc(clip(step.observation, 400))}</p>
      </div>
    `).join("");
  }).catch((error) => {
    if (token !== stepToken) return;
    const host = document.getElementById("steps");
    if (host) host.innerHTML = `<p class="form-error">${esc(error.message)}</p>`;
  });
}

async function decide(approvalId, approved, comment, card) {
  const buttons = card.querySelectorAll("button");
  buttons.forEach((button) => { button.disabled = true; });
  const errorEl = card.querySelector("[data-approval-error]");
  try {
    const body = { approved, decided_by: "web" };
    if (comment) body.comment = comment;
    const response = await fetch(`/approvals/${encodeURIComponent(approvalId)}/decide`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (response.status === 409) throw new Error("已经决定过");
    if (!response.ok) {
      let data = null;
      try { data = await response.json(); } catch (_error) { data = null; }
      throw new Error(errorText(response.status, data));
    }
    approvalKey = "";
    await loadApprovals();
    if (currentId) {
      const data = await refreshDetail(currentId);
      if (data && data.workflow && data.workflow.id === currentId) applyDetail(data);
    }
  } catch (error) {
    buttons.forEach((button) => { button.disabled = false; });
    if (errorEl) {
      errorEl.hidden = false;
      errorEl.textContent = error.message;
    }
  }
}

document.getElementById("submit-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const goal = document.getElementById("goal").value.trim();
  const budgetRaw = document.getElementById("budget").value.trim();
  const button = event.currentTarget.querySelector("button[type=submit]");
  if (!goal) {
    showError(formError, "目标不能为空");
    return;
  }
  const body = { goal };
  if (budgetRaw !== "") {
    const budget = Number(budgetRaw);
    if (Number.isNaN(budget) || budget < 0) {
      showError(formError, "预算要填一个不小于 0 的数字");
      return;
    }
    body.budget_usd = budget;
  }
  button.disabled = true;
  button.textContent = "规划中…";
  showError(formError, "");
  try {
    const data = await api("/workflows", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    document.getElementById("goal").value = "";
    document.getElementById("budget").value = "";
    await openWorkflow(data.workflow_id);
  } catch (error) {
    showError(formError, error.message);
  } finally {
    button.disabled = false;
    button.textContent = "提交";
  }
});

recentEl.addEventListener("click", (event) => {
  const button = event.target.closest("[data-id]");
  if (!button) return;
  openWorkflow(button.dataset.id);
});

approvalsEl.addEventListener("click", (event) => {
  const open = event.target.closest("[data-open-workflow]");
  if (open && open.dataset.openWorkflow) {
    openWorkflow(open.dataset.openWorkflow);
    return;
  }
  const decideButton = event.target.closest("[data-decide]");
  if (!decideButton) return;
  const card = decideButton.closest("[data-approval]");
  const comment = card.querySelector("input").value.trim();
  decide(card.dataset.approval, decideButton.dataset.decide === "yes", comment, card);
});

workflowEl.addEventListener("click", async (event) => {
  if (event.target.closest("[data-action=refresh-cost]")) {
    loadCostTrace();
    return;
  }
  const node = event.target.closest("[data-node]");
  if (!node || !currentId) return;
  selectedNode = node.dataset.node;
  const token = openToken;
  try {
    const data = await refreshDetail(currentId);
    if (token !== openToken) return;
    applyDetail(data);
  } catch (_error) {
    // 详情暂时刷新失败时，仍用内存里的任务行展示这一步。
  }
  if (token !== openToken) return;
  renderDag();
  fillNode(selectedNode);
});

window.addEventListener("resize", () => {
  if (!workflow || workflowEl.hidden) return;
  drawEdges((workflow.dag && workflow.dag.nodes) || []);
});

loadRecent();
loadApprovals();
setInterval(loadApprovals, 3000);
const initialId = new URL(location.href).searchParams.get("id");
if (initialId) openWorkflow(initialId);
