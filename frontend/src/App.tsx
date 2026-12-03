import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  FileText,
  GitBranch,
  Plus,
  Radio,
  RefreshCw,
  ShieldAlert,
  Wifi,
  WifiOff,
} from "lucide-react";
import {
  checkHealth,
  getWorkflowCost,
  getWorkflowDetail,
  getWorkflowTrace,
  listPendingApprovals,
  listWorkflows,
  subscribeWorkflowEvents,
} from "./api/client";
import { ApprovalPanel } from "./components/ApprovalPanel";
import { DagCanvas } from "./components/DagCanvas";
import { NodeInspector } from "./components/NodeInspector";
import { StatusBadge, formatMs, formatUsd } from "./components/StatusBadge";
import { TraceWaterfall } from "./components/TraceWaterfall";
import { WorkflowComposer } from "./components/WorkflowComposer";
import type {
  ApprovalItem,
  MergedNodeState,
  SseConnectionState,
  TaskStatus,
  TraceNodeSummary,
  WorkflowCostReport,
  WorkflowDetailResponse,
  WorkflowSseEvent,
  WorkflowStatus,
  WorkflowSummary,
  WorkflowTrace,
} from "./types/api";

type CenterTab = "dag" | "trace" | "approvals" | "output";

function buildNodeStateMap(detail: WorkflowDetailResponse | null): Record<string, MergedNodeState> {
  const map: Record<string, MergedNodeState> = {};
  if (!detail) return map;
  for (const spec of detail.workflow.dag?.nodes ?? []) {
    map[spec.id] = {
      node_id: spec.id,
      status: "UNSCHEDULED",
      attempt: 0,
      latest_task_id: null,
      answer: null,
    };
  }
  for (const task of detail.tasks) {
    if (!task.node_id) continue;
    const prev = map[task.node_id];
    map[task.node_id] = {
      node_id: task.node_id,
      status: task.status,
      attempt: (prev?.attempt ?? 0) + 1,
      latest_task_id: task.id,
      answer: task.answer,
    };
  }
  return map;
}

export default function App() {
  const [healthy, setHealthy] = useState<boolean | null>(null);
  const [workflows, setWorkflows] = useState<WorkflowSummary[]>([]);
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [activeWorkflowId, setActiveWorkflowId] = useState<string | null>(null);
  const [detail, setDetail] = useState<WorkflowDetailResponse | null>(null);
  const [liveNodeStates, setLiveNodeStates] = useState<Record<string, MergedNodeState>>({});
  const [liveWorkflowStatus, setLiveWorkflowStatus] = useState<WorkflowStatus | null>(null);
  const [cost, setCost] = useState<WorkflowCostReport | null>(null);
  const [trace, setTrace] = useState<WorkflowTrace | null>(null);
  const [sseState, setSseState] = useState<SseConnectionState>("idle");
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [tab, setTab] = useState<CenterTab>("dag");
  const [composerOpen, setComposerOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const refreshTimerRef = useRef<number | null>(null);

  const refreshSidebar = useCallback(async () => {
    const [ok, list, pending] = await Promise.all([
      checkHealth(),
      listWorkflows(30).catch(() => []),
      listPendingApprovals().catch(() => []),
    ]);
    setHealthy(ok);
    setWorkflows(list);
    setApprovals(pending);
    setActiveWorkflowId((prev) => prev ?? list[0]?.id ?? null);
  }, []);

  const refreshActiveWorkflow = useCallback(async (wfId: string) => {
    setRefreshing(true);
    try {
      const [wfDetail, wfCost, wfTrace, pending] = await Promise.all([
        getWorkflowDetail(wfId),
        getWorkflowCost(wfId).catch(() => null),
        getWorkflowTrace(wfId).catch(() => null),
        listPendingApprovals().catch(() => []),
      ]);
      setDetail(wfDetail);
      setLiveWorkflowStatus(wfDetail.workflow.status);
      setLiveNodeStates(buildNodeStateMap(wfDetail));
      setCost(wfCost);
      setTrace(wfTrace);
      setApprovals(pending);
    } finally {
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void refreshSidebar();
    const interval = window.setInterval(() => {
      void refreshSidebar();
    }, 10000);
    return () => window.clearInterval(interval);
  }, [refreshSidebar]);

  useEffect(() => {
    if (!activeWorkflowId) {
      setDetail(null);
      setCost(null);
      setTrace(null);
      setLiveNodeStates({});
      setLiveWorkflowStatus(null);
      setSseState("idle");
      return;
    }
    setSelectedNodeId(null);
    void refreshActiveWorkflow(activeWorkflowId);
  }, [activeWorkflowId, refreshActiveWorkflow]);

  const scheduleRefreshActiveWorkflow = useCallback(
    (wfId: string, delayMs = 150) => {
      if (refreshTimerRef.current !== null) {
        window.clearTimeout(refreshTimerRef.current);
      }
      refreshTimerRef.current = window.setTimeout(() => {
        refreshTimerRef.current = null;
        void refreshActiveWorkflow(wfId);
      }, delayMs);
    },
    [refreshActiveWorkflow]
  );

  useEffect(() => {
    return () => {
      if (refreshTimerRef.current !== null) {
        window.clearTimeout(refreshTimerRef.current);
      }
    };
  }, []);

  // 订阅实时 SSE（先收快照再收增量，带断线指数退避重连与突发事件刷新合并）
  useEffect(() => {
    if (!activeWorkflowId) return;
    const unsubscribe = subscribeWorkflowEvents({
      workflowId: activeWorkflowId,
      onStateChange: setSseState,
      onEvent: (ev: WorkflowSseEvent) => {
        if (ev.type === "workflow_state" || ev.type === "workflow_finished") {
          if (ev.status) {
            setLiveWorkflowStatus(ev.status as WorkflowStatus);
          }
          if (ev.status === "COMPLETED" || ev.status === "FAILED") {
            scheduleRefreshActiveWorkflow(activeWorkflowId, 80);
            void refreshSidebar();
          }
          return;
        }
        if (ev.node_id) {
          const nodeId = ev.node_id;
          setLiveNodeStates((prev) => {
            const existing = prev[nodeId] ?? {
              node_id: nodeId,
              status: "UNSCHEDULED" as const,
              attempt: 0,
              latest_task_id: null,
              answer: null,
            };
            const nextStatus = (ev.status ??
              (ev.type === "node_dispatched"
                ? "PENDING"
                : ev.type === "node_waiting_approval"
                  ? "WAITING_APPROVAL"
                  : existing.status)) as TaskStatus;
            return {
              ...prev,
              [nodeId]: {
                ...existing,
                status: nextStatus,
                attempt: ev.attempt ?? existing.attempt,
                latest_task_id: ev.task_id ?? existing.latest_task_id,
                answer: ev.answer !== undefined ? ev.answer : existing.answer,
              },
            };
          });
          if (
            ev.type === "node_finished" ||
            ev.type === "node_waiting_approval" ||
            ev.type === "node_dispatched"
          ) {
            scheduleRefreshActiveWorkflow(activeWorkflowId, 150);
          }
        }
      },
    });
    return unsubscribe;
  }, [activeWorkflowId, scheduleRefreshActiveWorkflow, refreshSidebar]);

  const traceByNode = useMemo<Record<string, TraceNodeSummary>>(() => {
    const out: Record<string, TraceNodeSummary> = {};
    for (const n of trace?.nodes ?? []) {
      out[n.node_id] = n;
    }
    return out;
  }, [trace]);

  const pendingApprovalNodes = useMemo(() => {
    const set = new Set<string>();
    for (const a of approvals) {
      if (a.workflow_id === activeWorkflowId && a.node_id) {
        set.add(a.node_id);
      }
    }
    return set;
  }, [approvals, activeWorkflowId]);

  const selectedSpec = useMemo(
    () => detail?.workflow.dag?.nodes.find((n) => n.id === selectedNodeId) ?? null,
    [detail, selectedNodeId]
  );

  const selectedNodeTasks = useMemo(
    () => (detail?.tasks ?? []).filter((t) => t.node_id === selectedNodeId),
    [detail, selectedNodeId]
  );

  const currentStatus = liveWorkflowStatus ?? detail?.workflow.status ?? "PLANNING";

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-slate-950 text-slate-100">
      {/* 顶栏 */}
      <header className="flex h-14 shrink-0 items-center justify-between border-b border-slate-800/90 bg-slate-950/90 px-4">
        <div className="flex items-center gap-3">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600/20 text-indigo-400 ring-1 ring-indigo-500/35">
            <GitBranch className="h-4 w-4" />
          </div>
          <div>
            <h1 className="text-sm font-semibold tracking-tight text-slate-100">
              Agent Platform Workbench
            </h1>
            <p className="text-[11px] text-slate-500">
              DAG Multi-Agent Orchestrator · HITL · Budget Gate · Trace
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2.5">
          <div
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[11px] ${
              healthy
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                : healthy === false
                  ? "border-rose-500/30 bg-rose-500/10 text-rose-300"
                  : "border-slate-700 bg-slate-900 text-slate-400"
            }`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                healthy ? "bg-emerald-400" : healthy === false ? "bg-rose-400" : "bg-slate-500"
              }`}
            />
            {healthy ? "API OK" : healthy === false ? "API Offline" : "Checking"}
          </div>

          <button
            type="button"
            onClick={() => setTab("approvals")}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
              approvals.length > 0
                ? "border-amber-500/45 bg-amber-500/15 text-amber-200 hover:bg-amber-500/25"
                : "border-slate-800 bg-slate-900 text-slate-400 hover:text-slate-200"
            }`}
          >
            <ShieldAlert className="h-3.5 w-3.5" />
            审批 ({approvals.length})
          </button>

          <button
            type="button"
            onClick={() => setComposerOpen(true)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-indigo-500"
          >
            <Plus className="h-3.5 w-3.5" />
            新建 Workflow
          </button>
        </div>
      </header>

      {/* 主体三栏 */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* 左栏：Workflow 列表 */}
        <aside className="flex w-72 shrink-0 flex-col border-r border-slate-800/90 bg-slate-950/70">
          <div className="flex items-center justify-between border-b border-slate-800/80 px-3.5 py-2.5">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              最近 Workflows ({workflows.length})
            </span>
            <button
              type="button"
              onClick={() => {
                void refreshSidebar();
                if (activeWorkflowId) void refreshActiveWorkflow(activeWorkflowId);
              }}
              className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
              title="刷新列表"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} />
            </button>
          </div>

          <div className="flex-1 space-y-1.5 overflow-y-auto p-2.5">
            {workflows.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-800 p-5 text-center text-xs text-slate-500">
                暂无 Workflow 记录。点击右上角「新建 Workflow」发起任务。
              </div>
            ) : (
              workflows.map((wf) => {
                const isActive = wf.id === activeWorkflowId;
                return (
                  <button
                    key={wf.id}
                    type="button"
                    onClick={() => setActiveWorkflowId(wf.id)}
                    className={`w-full rounded-xl border p-3 text-left transition ${
                      isActive
                        ? "border-indigo-500/60 bg-indigo-500/10"
                        : "border-slate-800/80 bg-slate-900/50 hover:border-slate-700 hover:bg-slate-900"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-[10px] text-slate-500">
                        {wf.id.slice(0, 8)}
                      </span>
                      <StatusBadge status={wf.status} compact />
                    </div>
                    <p className="mt-1.5 line-clamp-2 text-xs leading-relaxed text-slate-200">
                      {wf.goal}
                    </p>
                    <div className="mt-2 flex items-center justify-between font-mono text-[10px] text-slate-500">
                      <span>{wf.created_at}</span>
                      <span>
                        {wf.budget_usd !== null ? `预算 ${formatUsd(wf.budget_usd)}` : "无限预算"}
                      </span>
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </aside>

        {/* 中栏：主视图 */}
        <main className="flex min-w-0 flex-1 flex-col overflow-hidden p-4">
          {detail ? (
            <>
              {/* Workflow 摘要条 */}
              <div className="mb-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800/90 bg-slate-900/60 px-4 py-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <StatusBadge status={currentStatus} />
                    <span className="font-mono text-xs text-slate-500">
                      {detail.workflow.id}
                    </span>
                    <span className="inline-flex items-center gap-1 rounded-full border border-slate-700/80 bg-slate-950 px-2 py-0.5 font-mono text-[10px] text-slate-400">
                      {sseState === "live" ? (
                        <>
                          <Wifi className="h-3 w-3 text-emerald-400" />
                          SSE LIVE
                        </>
                      ) : sseState === "reconnecting" || sseState === "connecting" ? (
                        <>
                          <Radio className="h-3 w-3 animate-pulse text-amber-400" />
                          {sseState.toUpperCase()}
                        </>
                      ) : sseState === "error" ? (
                        <>
                          <WifiOff className="h-3 w-3 text-rose-400" />
                          SSE ERROR
                        </>
                      ) : (
                        <>
                          <Radio className="h-3 w-3 text-slate-500" />
                          SSE {sseState.toUpperCase()}
                        </>
                      )}
                    </span>
                  </div>
                  <p className="mt-1.5 truncate text-sm font-medium text-slate-100">
                    {detail.workflow.goal}
                  </p>
                </div>

                <div className="flex shrink-0 items-center gap-4 font-mono text-xs">
                  <div>
                    <div className="text-[10px] text-slate-500">总耗时</div>
                    <div className="text-slate-200">{formatMs(trace?.duration_ms)}</div>
                  </div>
                  <div>
                    <div className="text-[10px] text-slate-500">已花 / 预算</div>
                    <div className="text-emerald-300">
                      {formatUsd(cost?.cost_usd)} /{" "}
                      {cost?.budget_usd !== null && cost?.budget_usd !== undefined
                        ? formatUsd(cost.budget_usd)
                        : "∞"}
                    </div>
                  </div>
                </div>
              </div>

              {/* 视图切换标签 */}
              <div className="mb-3 flex items-center gap-1.5">
                {(
                  [
                    { id: "dag", label: "DAG 拓扑视图", icon: GitBranch },
                    { id: "trace", label: "Trace 瀑布流 & 成本", icon: Activity },
                    {
                      id: "approvals",
                      label: `HITL 审批队列 (${approvals.length})`,
                      icon: ShieldAlert,
                    },
                    { id: "output", label: "最终产出", icon: FileText },
                  ] as const
                ).map(({ id, label, icon: Icon }) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => setTab(id)}
                    className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
                      tab === id
                        ? "border-indigo-500/60 bg-indigo-500/15 text-indigo-200"
                        : "border-slate-800 bg-slate-900/50 text-slate-400 hover:border-slate-700 hover:text-slate-200"
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5" />
                    {label}
                  </button>
                ))}
              </div>

              {/* 主内容区 */}
              <div className="min-h-0 flex-1">
                {tab === "dag" && (
                  <DagCanvas
                    dag={detail.workflow.dag}
                    nodeStates={liveNodeStates}
                    traceByNode={traceByNode}
                    criticalPath={trace?.critical_path ?? []}
                    selectedNodeId={selectedNodeId}
                    pendingApprovalNodes={pendingApprovalNodes}
                    onSelectNode={setSelectedNodeId}
                  />
                )}
                {tab === "trace" && (
                  <TraceWaterfall
                    trace={trace}
                    cost={cost}
                    onSelectNode={(nodeId) => {
                      setSelectedNodeId(nodeId);
                    }}
                  />
                )}
                {tab === "approvals" && (
                  <ApprovalPanel
                    approvals={approvals}
                    activeWorkflowId={activeWorkflowId}
                    onSelectWorkflow={(wfId) => {
                      setActiveWorkflowId(wfId);
                      setTab("dag");
                    }}
                    onDecided={() => {
                      void refreshSidebar();
                      if (activeWorkflowId) void refreshActiveWorkflow(activeWorkflowId);
                    }}
                  />
                )}
                {tab === "output" && (
                  <div className="h-full overflow-y-auto rounded-xl border border-slate-800 bg-slate-900/70 p-5">
                    {detail.workflow.final_output ? (
                      <pre className="whitespace-pre-wrap break-words font-sans text-sm leading-relaxed text-slate-100">
                        {detail.workflow.final_output}
                      </pre>
                    ) : (
                      <div className="flex h-full items-center justify-center text-sm text-slate-500">
                        Workflow 尚未生成最终产出（当前状态：{currentStatus}）。
                      </div>
                    )}
                  </div>
                )}
              </div>
            </>
          ) : (
            <div className="flex h-full flex-col items-center justify-center rounded-2xl border border-dashed border-slate-800 bg-slate-900/30 p-8 text-center">
              <GitBranch className="mb-3 h-10 w-10 text-slate-700" />
              <p className="text-sm font-medium text-slate-300">
                选择一个 Workflow，或提交新的多 Agent 目标
              </p>
              <p className="mt-1.5 max-w-md text-xs leading-relaxed text-slate-500">
                支持实时 DAG 拓扑与关键路径高亮、SSE 快照+增量推送、HITL 人工审批介入、节点级步骤与工具回读查看，以及 90% 预算闸门监控。
              </p>
              <button
                type="button"
                onClick={() => setComposerOpen(true)}
                className="mt-4 inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-500"
              >
                <Plus className="h-3.5 w-3.5" />
                新建 Workflow
              </button>
            </div>
          )}
        </main>

        {/* 右栏：节点详情与步骤抽屉 */}
        <div className="hidden w-96 shrink-0 border-l border-slate-800/90 bg-slate-950/60 p-3 xl:block">
          <NodeInspector
            spec={selectedSpec}
            state={selectedNodeId ? liveNodeStates[selectedNodeId] ?? null : null}
            nodeTasks={selectedNodeTasks}
            traceSummary={selectedNodeId ? traceByNode[selectedNodeId] : undefined}
            onClose={() => setSelectedNodeId(null)}
            onTaskCancelled={() => {
              if (activeWorkflowId) void refreshActiveWorkflow(activeWorkflowId);
            }}
          />
        </div>
      </div>

      <WorkflowComposer
        open={composerOpen}
        onClose={() => setComposerOpen(false)}
        onCreated={(wfId) => {
          setActiveWorkflowId(wfId);
          setTab("dag");
          void refreshSidebar();
        }}
      />
    </div>
  );
}
