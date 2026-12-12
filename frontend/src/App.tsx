import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  Activity,
  Database,
  FileText,
  GitBranch,
  KeyRound,
  Layers,
  Plus,
  Radio,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Wifi,
  WifiOff,
} from "lucide-react";
import {
  checkHealth,
  getAuthMe,
  getStoredApiKey,
  getWorkflowArtifacts,
  getWorkflowCost,
  getWorkflowDetail,
  getWorkflowTrace,
  listBrands,
  listPendingApprovals,
  listWorkflows,
  setStoredApiKey,
  subscribeWorkflowEvents,
} from "./api/client";
import { ApprovalPanel } from "./components/ApprovalPanel";
import { ArtifactsPanel } from "./components/ArtifactsPanel";
import { BrandMemoryPanel } from "./components/BrandMemoryPanel";
import { DagCanvas } from "./components/DagCanvas";
import { NodeInspector } from "./components/NodeInspector";
import { StatusBadge, formatMs, formatUsd } from "./components/StatusBadge";
import { TraceWaterfall } from "./components/TraceWaterfall";
import { WorkflowComposer } from "./components/WorkflowComposer";
import type {
  ApprovalItem,
  ArtifactRecord,
  AuthMeResponse,
  BrandSummaryItem,
  MergedNodeState,
  RevisionEventItem,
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

type CenterTab = "dag" | "artifacts" | "trace" | "approvals" | "memory" | "output";

function buildNodeStateMap(detail: WorkflowDetailResponse | null): Record<string, MergedNodeState> {
  const map: Record<string, MergedNodeState> = {};
  if (!detail) return map;
  for (const spec of detail.workflow.dag?.nodes ?? []) {
    map[spec.id] = {
      node_id: spec.id,
      status: "UNSCHEDULED",
      attempt: 0,
      revision_round: 0,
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
      revision_round: Math.max(prev?.revision_round ?? 0, task.revision_round ?? 0),
      latest_task_id: task.id,
      answer: task.answer,
    };
  }
  return map;
}

export default function App() {
  const [healthy, setHealthy] = useState<boolean | null>(null);
  const [authState, setAuthState] = useState<AuthMeResponse | null>(null);
  const [apiKeyDraft, setApiKeyDraft] = useState(() => getStoredApiKey());
  const [authModalOpen, setAuthModalOpen] = useState(false);

  const [domainFilter, setDomainFilter] = useState<string>("all");
  const [workflows, setWorkflows] = useState<WorkflowSummary[]>([]);
  const [brands, setBrands] = useState<BrandSummaryItem[]>([]);
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [activeWorkflowId, setActiveWorkflowId] = useState<string | null>(null);
  const [detail, setDetail] = useState<WorkflowDetailResponse | null>(null);
  const [artifacts, setArtifacts] = useState<ArtifactRecord[]>([]);
  const [liveNodeStates, setLiveNodeStates] = useState<Record<string, MergedNodeState>>({});
  const [liveWorkflowStatus, setLiveWorkflowStatus] = useState<WorkflowStatus | null>(null);
  const [revisionEvents, setRevisionEvents] = useState<RevisionEventItem[]>([]);
  const [cost, setCost] = useState<WorkflowCostReport | null>(null);
  const [trace, setTrace] = useState<WorkflowTrace | null>(null);
  const [sseState, setSseState] = useState<SseConnectionState>("idle");
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [tab, setTab] = useState<CenterTab>("dag");
  const [composerOpen, setComposerOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const refreshTimerRef = useRef<number | null>(null);

  const refreshSidebar = useCallback(async () => {
    const [ok, auth] = await Promise.all([
      checkHealth(),
      getAuthMe().catch(() => null),
    ]);
    setHealthy(ok);
    setAuthState(auth);
    if (auth?.auth_enabled && !auth.authenticated) {
      setAuthModalOpen(true);
      setWorkflows([]);
      setApprovals([]);
      setBrands([]);
      return;
    }
    const [list, pending, brandList] = await Promise.all([
      listWorkflows(30, domainFilter).catch(() => []),
      listPendingApprovals().catch(() => []),
      listBrands().catch(() => []),
    ]);
    setWorkflows(list);
    setApprovals(pending);
    setBrands(brandList);
    setActiveWorkflowId((prev) => {
      if (prev && list.some((w) => w.id === prev)) return prev;
      return list[0]?.id ?? null;
    });
  }, [domainFilter]);

  const refreshActiveWorkflow = useCallback(async (wfId: string) => {
    setRefreshing(true);
    try {
      const [wfDetail, wfArts, wfCost, wfTrace, pending] = await Promise.all([
        getWorkflowDetail(wfId),
        getWorkflowArtifacts(wfId).catch(() => []),
        getWorkflowCost(wfId).catch(() => null),
        getWorkflowTrace(wfId).catch(() => null),
        listPendingApprovals().catch(() => []),
      ]);
      setDetail(wfDetail);
      setArtifacts(wfArts);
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
      setArtifacts([]);
      setCost(null);
      setTrace(null);
      setLiveNodeStates({});
      setLiveWorkflowStatus(null);
      setRevisionEvents([]);
      setSseState("idle");
      return;
    }
    setSelectedNodeId(null);
    setRevisionEvents([]);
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

  // 订阅实时 SSE（含 Critic–Revise node_revision_requested 事件）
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
          if (ev.status === "COMPLETED" || ev.status === "FAILED" || ev.status === "CANCELLED") {
            scheduleRefreshActiveWorkflow(activeWorkflowId, 80);
            void refreshSidebar();
          }
          return;
        }
        if (ev.type === "node_revision_requested" && ev.target_node) {
          setRevisionEvents((prev) => [
            {
              from_node: ev.from_node || "reviewer",
              target_node: ev.target_node!,
              revision_round: ev.revision_round ?? 1,
              max_revisions: ev.max_revisions,
              issues_count: ev.issues_count,
              summary: ev.summary,
              escalated_to_approval: ev.escalated_to_approval,
              ts: new Date().toLocaleTimeString(),
            },
            ...prev.slice(0, 9),
          ]);
          setLiveNodeStates((prev) => {
            const target = ev.target_node!;
            const existing = prev[target] ?? {
              node_id: target,
              status: "PENDING" as const,
              attempt: 1,
              revision_round: 0,
              latest_task_id: null,
              answer: null,
            };
            return {
              ...prev,
              [target]: {
                ...existing,
                status: ev.escalated_to_approval ? "WAITING_APPROVAL" : "PENDING",
                revision_round: ev.revision_round ?? (existing.revision_round ?? 0) + 1,
              },
            };
          });
          scheduleRefreshActiveWorkflow(activeWorkflowId, 120);
          return;
        }
        if (ev.node_id) {
          const nodeId = ev.node_id;
          setLiveNodeStates((prev) => {
            const existing = prev[nodeId] ?? {
              node_id: nodeId,
              status: "UNSCHEDULED" as const,
              attempt: 0,
              revision_round: 0,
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

  const activeWorkflowMeta = (detail?.workflow.metadata ?? {}) as Record<string, unknown>;
  const activeBrandId =
    (typeof activeWorkflowMeta.brand_id === "string" && activeWorkflowMeta.brand_id) ||
    detail?.workflow.brand_id ||
    null;
  const activeChannels = Array.isArray(activeWorkflowMeta.channels)
    ? activeWorkflowMeta.channels.map((c) => String(c))
    : null;

  const pendingCandidateCount = useMemo(
    () => brands.reduce((acc, b) => acc + (b.candidate_memories || 0), 0),
    [brands]
  );

  const currentStatus = liveWorkflowStatus ?? detail?.workflow.status ?? "PLANNING";

  const handleSaveApiKey = (e: FormEvent) => {
    e.preventDefault();
    setStoredApiKey(apiKeyDraft);
    setAuthModalOpen(false);
    void refreshSidebar();
  };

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
              Agent Platform · ad_studio Workbench
            </h1>
            <p className="text-[11px] text-slate-500">
              多 Agent 广告投放与合规编排 · L2 黑板 · L3/L4 品牌记忆 · 引擎级 HITL 与合规硬门禁
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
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

          {authState?.auth_enabled && (
            <button
              type="button"
              onClick={() => setAuthModalOpen(true)}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors ${
                authState.authenticated
                  ? "border-slate-700 bg-slate-900 text-slate-300 hover:text-slate-100"
                  : "border-rose-500/50 bg-rose-500/15 text-rose-200"
              }`}
            >
              <KeyRound className="h-3.5 w-3.5" />
              {authState.authenticated
                ? authState.principal?.tenant_id || "已认证"
                : "输入 API Key"}
            </button>
          )}

          <button
            type="button"
            onClick={() => setTab("memory")}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors ${
              tab === "memory"
                ? "border-indigo-500/60 bg-indigo-500/15 text-indigo-200"
                : pendingCandidateCount > 0
                  ? "border-amber-500/40 bg-amber-500/10 text-amber-200 hover:bg-amber-500/20"
                  : "border-slate-800 bg-slate-900 text-slate-300 hover:text-slate-100"
            }`}
          >
            <Database className="h-3.5 w-3.5" />
            品牌记忆
            {pendingCandidateCount > 0 && (
              <span className="num-tabular font-mono text-[11px] text-amber-300">
                (待审 {pendingCandidateCount})
              </span>
            )}
          </button>

          <button
            type="button"
            onClick={() => setTab("approvals")}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors ${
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
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-indigo-500"
          >
            <Plus className="h-3.5 w-3.5" />
            新建 Workflow
          </button>
        </div>
      </header>

      {/* 主体三栏 */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* 左栏：Workflow 列表 + 领域筛选 */}
        <aside className="flex w-72 shrink-0 flex-col border-r border-slate-800/90 bg-slate-950/70">
          <div className="space-y-2 border-b border-slate-800/80 px-3 py-2.5">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-slate-300">
                工作流记录 ({workflows.length})
              </span>
              <button
                type="button"
                onClick={() => {
                  void refreshSidebar();
                  if (activeWorkflowId) void refreshActiveWorkflow(activeWorkflowId);
                }}
                className="rounded p-1 text-slate-400 transition-colors hover:bg-slate-800 hover:text-slate-200"
                title="刷新列表"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} />
              </button>
            </div>
            <div className="grid grid-cols-3 rounded-lg border border-slate-800 bg-slate-900/70 p-0.5 text-[11px]">
              {[
                { id: "all", label: "全部" },
                { id: "ad_studio", label: "ad_studio" },
                { id: "general", label: "general" },
              ].map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setDomainFilter(opt.id)}
                  className={`rounded-md py-1 font-medium transition-colors ${
                    domainFilter === opt.id
                      ? "bg-slate-800 text-slate-100"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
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
                    onClick={() => {
                      setActiveWorkflowId(wf.id);
                      if (tab === "memory") setTab("dag");
                    }}
                    className={`w-full rounded-xl border p-3 text-left transition-colors ${
                      isActive
                        ? "border-indigo-500/60 bg-indigo-500/10"
                        : "border-slate-800/80 bg-slate-900/50 hover:border-slate-700 hover:bg-slate-900"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-[10px] text-slate-400">
                        {wf.domain || "general"}
                        {wf.brand_id ? ` · ${wf.brand_id}` : ""}
                      </span>
                      <StatusBadge status={wf.status} compact />
                    </div>
                    <p className="mt-1.5 line-clamp-2 text-xs leading-relaxed text-slate-200">
                      {wf.goal}
                    </p>
                    <div className="num-tabular mt-2 flex items-center justify-between font-mono text-[10px] text-slate-500">
                      <span>{wf.created_at.slice(0, 16)}</span>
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
          {tab === "memory" ? (
            <BrandMemoryPanel
              brands={brands}
              initialBrandId={activeBrandId}
              onBrandsChanged={() => {
                void refreshSidebar();
              }}
            />
          ) : detail ? (
            <>
              {/* Workflow 摘要条 */}
              <div className="mb-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800/90 bg-slate-900/60 px-4 py-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <StatusBadge status={currentStatus} />
                    <span className="font-mono text-xs text-indigo-300">
                      {detail.workflow.domain || "general"}
                      {detail.workflow.playbook_id ? ` / ${detail.workflow.playbook_id}` : ""}
                    </span>
                    {activeBrandId && (
                      <span className="font-mono text-xs text-emerald-300">
                        brand:{activeBrandId}
                      </span>
                    )}
                    <span className="font-mono text-xs text-slate-500">
                      {detail.workflow.id.slice(0, 12)}
                    </span>
                    <span className="inline-flex items-center gap-1 font-mono text-[11px] text-slate-400">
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

                <div className="num-tabular flex shrink-0 items-center gap-4 font-mono text-xs">
                  <div>
                    <div className="text-[11px] text-slate-500">总耗时</div>
                    <div className="text-slate-200">{formatMs(trace?.duration_ms)}</div>
                  </div>
                  <div>
                    <div className="text-[11px] text-slate-500">已花 / 预算</div>
                    <div className="text-emerald-300">
                      {formatUsd(cost?.cost_usd)} /{" "}
                      {cost?.budget_usd !== null && cost?.budget_usd !== undefined
                        ? formatUsd(cost.budget_usd)
                        : "∞"}
                    </div>
                  </div>
                </div>
              </div>

              {/* 实时 Critic–Revise 审校打回提示条 */}
              {revisionEvents.length > 0 && (
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-950/20 px-3.5 py-2 text-xs text-amber-200">
                  <div className="flex items-center gap-2">
                    <RotateCcw className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                    <span>
                      审校返修触发：<strong>{revisionEvents[0].from_node}</strong> →{" "}
                      <strong>{revisionEvents[0].target_node}</strong>（第{" "}
                      {revisionEvents[0].revision_round} 轮
                      {revisionEvents[0].issues_count ? `，${revisionEvents[0].issues_count} 项问题` : ""}
                      {revisionEvents[0].escalated_to_approval ? "，已升格人工裁决" : ""}）
                    </span>
                  </div>
                  <span className="font-mono text-[11px] text-amber-300/80">
                    {revisionEvents[0].ts}
                  </span>
                </div>
              )}

              {/* 视图切换标签 */}
              <div className="mb-3 flex flex-wrap items-center gap-1.5">
                {(
                  [
                    { id: "dag", label: "DAG 拓扑视图", icon: GitBranch },
                    {
                      id: "artifacts",
                      label: `黑板产物 & 合规 (${artifacts.length})`,
                      icon: Layers,
                    },
                    { id: "trace", label: "Trace 瀑布流 & 成本", icon: Activity },
                    {
                      id: "approvals",
                      label: `HITL 审批 (${approvals.length})`,
                      icon: ShieldAlert,
                    },
                    { id: "memory", label: "品牌记忆 & 规则", icon: Database },
                    { id: "output", label: "最终产出", icon: FileText },
                  ] as const
                ).map(({ id, label, icon: Icon }) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => setTab(id)}
                    className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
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
                {tab === "artifacts" && (
                  <ArtifactsPanel
                    artifacts={artifacts}
                    brandId={activeBrandId}
                    channels={activeChannels}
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
              <p className="text-sm font-medium text-slate-200">
                选择一个工作流，或新建广告投放策划与合规任务
              </p>
              <p className="mt-1.5 max-w-md text-xs leading-relaxed text-slate-400">
                内置 ad_studio 行业 Playbook（竞品实网检索 ∥ 预算测算 → 创意包 ⇄ 广告法确定性合规闭环 → HITL 审批投放）、L2 共享黑板 Diff 与 L3/L4 品牌长期记忆管理。
              </p>
              <div className="mt-4 flex items-center gap-2.5">
                <button
                  type="button"
                  onClick={() => setComposerOpen(true)}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white transition-colors hover:bg-indigo-500"
                >
                  <Plus className="h-3.5 w-3.5" />
                  新建 Workflow
                </button>
                <button
                  type="button"
                  onClick={() => setTab("memory")}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-xs font-medium text-slate-200 transition-colors hover:border-slate-600"
                >
                  <Database className="h-3.5 w-3.5" />
                  管理品牌记忆与红线
                </button>
              </div>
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
        brands={brands}
        onClose={() => setComposerOpen(false)}
        onCreated={(wfId) => {
          setActiveWorkflowId(wfId);
          setTab("dag");
          void refreshSidebar();
        }}
      />

      {/* 可选 API Key 鉴权弹窗（仅在后端配置 API_AUTH_KEYS 时展示） */}
      {authModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/85 p-4 backdrop-blur-sm">
          <form
            onSubmit={handleSaveApiKey}
            className="w-full max-w-md space-y-4 rounded-2xl border border-slate-800 bg-slate-900 p-5 shadow-2xl"
          >
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <KeyRound className="h-4 w-4 text-indigo-400" />
              工作台 API Key 鉴权
            </div>
            <p className="text-xs leading-relaxed text-slate-400">
              服务端已启用租户鉴权（API_AUTH_KEYS）。请输入授权 Key（仅存于当前浏览器会话 sessionStorage）。
            </p>
            <input
              type="password"
              value={apiKeyDraft}
              onChange={(e) => setApiKeyDraft(e.target.value)}
              placeholder="输入 X-API-Key..."
              className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100 focus:border-indigo-400 focus:outline-none"
            />
            <div className="flex justify-end gap-2">
              {authState?.authenticated && (
                <button
                  type="button"
                  onClick={() => setAuthModalOpen(false)}
                  className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
                >
                  关闭
                </button>
              )}
              <button
                type="submit"
                className="rounded-lg bg-indigo-600 px-4 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-indigo-500"
              >
                确认并连接
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
