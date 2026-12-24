import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  Activity,
  ArrowLeft,
  ArrowRight,
  Database,
  FileText,
  GitBranch,
  GitCompareArrows,
  KeyRound,
  Layers,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Radio,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldAlert,
  Sparkles,
  Sun,
  Swords,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import {
  checkHealth,
  getActorGraph,
  getArenaReport,
  getAuthMe,
  getStoredApiKey,
  getWorkflowArtifacts,
  getWorkflowCost,
  getWorkflowDetail,
  getWorkflowTrace,
  listBrands,
  listPendingApprovals,
  listWorkflows,
  runArenaWorkflow,
  seedDemoBrandLumi,
  setStoredApiKey,
  subscribeWorkflowEvents,
} from "./api/client";
import { ActorTimelineCanvas } from "./components/ActorTimelineCanvas";
import { ApprovalPanel } from "./components/ApprovalPanel";
import { ArenaBracketPanel } from "./components/ArenaBracketPanel";
import { ArtifactsPanel } from "./components/ArtifactsPanel";
import { BrandMemoryPanel } from "./components/BrandMemoryPanel";
import { CommandPalette } from "./components/CommandPalette";
import { CopyButton } from "./components/CopyButton";
import { DagCanvas } from "./components/DagCanvas";
import { EvolutionDiffPanel } from "./components/EvolutionDiffPanel";
import { NodeInspector } from "./components/NodeInspector";
import { StatusBadge, formatMs, formatUsd } from "./components/StatusBadge";
import { useToast } from "./components/Toast";
import { TraceWaterfall } from "./components/TraceWaterfall";
import {
  WorkflowComposer,
  type ComposerInitialPreset,
} from "./components/WorkflowComposer";
import type {
  ActorGraphSnapshot,
  ApprovalItem,
  ArenaReport,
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
import { useTheme } from "./utils/theme";

type CenterTab = "dag" | "arena" | "evolution" | "artifacts" | "trace" | "approvals" | "memory" | "output";
type StatusFilter = "all" | "RUNNING" | "COMPLETED" | "FAILED" | "WAITING_APPROVAL";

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
  const toast = useToast();
  const { theme, toggleTheme } = useTheme();

  const [healthy, setHealthy] = useState<boolean | null>(null);
  const [authState, setAuthState] = useState<AuthMeResponse | null>(null);
  const [apiKeyDraft, setApiKeyDraft] = useState(() => getStoredApiKey());
  const [authModalOpen, setAuthModalOpen] = useState(false);

  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);

  const [domainFilter, setDomainFilter] = useState<string>("all");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [wfSearch, setWfSearch] = useState("");
  const [goalExpanded, setGoalExpanded] = useState(false);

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
  const [actorGraph, setActorGraph] = useState<ActorGraphSnapshot | null>(null);
  const [arenaReport, setArenaReport] = useState<ArenaReport | null>(null);
  const [arenaRunning, setArenaRunning] = useState(false);
  const [arenaBrand, setArenaBrand] = useState<string>("brand_lumi");
  const [evoRefreshToken, setEvoRefreshToken] = useState(0);
  const [sseState, setSseState] = useState<SseConnectionState>("idle");
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [tab, setTab] = useState<CenterTab>("dag");
  const [composerOpen, setComposerOpen] = useState(false);
  const [composerPreset, setComposerPreset] = useState<ComposerInitialPreset | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [seedingDemo, setSeedingDemo] = useState(false);
  const refreshTimerRef = useRef<number | null>(null);

  const handleLaunchArena = useCallback(async (brandOverride?: string) => {
    const targetBrand = brandOverride || arenaBrand || "brand_lumi";
    const goalMap: Record<string, string> = {
      brand_lumi: "露米敏感肌修护霜小红书+抖音换季对抗进化投放策划",
      brand_vitalpeak: "维峰营养深海鱼油（功能性保健品）合规与抗差评进化投放策划",
      brand_sonicarc: "声弧 SA-Pro 降噪耳机（3C）通勤耳压/断连差评对抗进化投放策划",
    };
    setArenaRunning(true);
    try {
      const report = await runArenaWorkflow({
        goal: goalMap[targetBrand] || `${targetBrand} 对抗进化广告策划`,
        brand_id: targetBrand,
        channels: ["xiaohongshu", "douyin"],
        generations: 3,
        population_size: 4,
        mode: "auto",
      });
      toast.push(`竞技场完成！冠军：${report.champion.node_id}（有效分 ${report.champion.effective_rating.toFixed(1)}）`, "success");
      setEvoRefreshToken((t) => t + 1);
      await refreshSidebar();
      setActiveWorkflowId(report.workflow_id);
      setTab("arena");
    } catch (err) {
      toast.push(err instanceof Error ? err.message : "启动竞技场失败", "error");
    } finally {
      setArenaRunning(false);
    }
  }, [arenaBrand, toast]);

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
      listWorkflows(50, domainFilter).catch(() => []),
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
      const [wfDetail, wfArts, wfCost, wfTrace, pending, aGraph, aRep] = await Promise.all([
        getWorkflowDetail(wfId),
        getWorkflowArtifacts(wfId).catch(() => []),
        getWorkflowCost(wfId).catch(() => null),
        getWorkflowTrace(wfId).catch(() => null),
        listPendingApprovals().catch(() => []),
        getActorGraph(wfId).catch(() => null),
        getArenaReport(wfId).catch(() => ({ workflow_id: wfId, arena_report: null })),
      ]);
      setDetail(wfDetail);
      setArtifacts(wfArts);
      setLiveWorkflowStatus(wfDetail.workflow.status);
      setLiveNodeStates(buildNodeStateMap(wfDetail));
      setCost(wfCost);
      setTrace(wfTrace);
      setApprovals(pending);
      setActorGraph(aGraph);
      setArenaReport(aRep.arena_report);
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
      setActorGraph(null);
      setArenaReport(null);
      setLiveNodeStates({});
      setLiveWorkflowStatus(null);
      setRevisionEvents([]);
      setSseState("idle");
      return;
    }
    setSelectedNodeId(null);
    setRevisionEvents([]);
    setGoalExpanded(false);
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

  // Global keyboard shortcuts: Cmd/Ctrl+K palette, Esc dismiss inspector/modal
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((v) => !v);
      } else if (e.key === "Escape") {
        if (paletteOpen) {
          setPaletteOpen(false);
        } else if (selectedNodeId) {
          setSelectedNodeId(null);
        } else if (mobileDrawerOpen) {
          setMobileDrawerOpen(false);
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [paletteOpen, selectedNodeId, mobileDrawerOpen]);

  // Real-time SSE subscription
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

  const filteredWorkflows = useMemo(() => {
    const q = wfSearch.trim().toLowerCase();
    return workflows.filter((wf) => {
      if (statusFilter === "WAITING_APPROVAL") {
        if (!approvals.some((a) => a.workflow_id === wf.id)) return false;
      } else if (statusFilter !== "all" && wf.status !== statusFilter) {
        return false;
      }
      if (!q) return true;
      return (
        wf.goal.toLowerCase().includes(q) ||
        wf.id.toLowerCase().includes(q) ||
        (wf.brand_id ?? "").toLowerCase().includes(q) ||
        (wf.domain ?? "").toLowerCase().includes(q)
      );
    });
  }, [workflows, statusFilter, wfSearch, approvals]);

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
  const totalDagNodes = detail?.workflow.dag?.nodes?.length ?? 0;
  const completedDagNodes = useMemo(() => {
    if (!detail) return 0;
    return (detail.workflow.dag?.nodes ?? []).filter(
      (n) => liveNodeStates[n.id]?.status === "COMPLETED"
    ).length;
  }, [detail, liveNodeStates]);
  const nodeProgressPct = totalDagNodes > 0 ? Math.round((completedDagNodes / totalDagNodes) * 100) : 0;

  const budgetPct =
    cost?.budget_usd && cost.budget_usd > 0
      ? Math.min(100, Math.round((cost.cost_usd / cost.budget_usd) * 100))
      : null;

  const openComposerWithPreset = (preset?: ComposerInitialPreset | null) => {
    setComposerPreset(preset ?? null);
    setComposerOpen(true);
  };

  const handleSeedDemo = async () => {
    setSeedingDemo(true);
    try {
      await seedDemoBrandLumi();
      toast.push("已初始化露米 (brand_lumi) 演示品牌档案", "success");
      await refreshSidebar();
      setTab("memory");
    } catch (err: unknown) {
      toast.push(err instanceof Error ? err.message : "初始化失败", "error");
    } finally {
      setSeedingDemo(false);
    }
  };

  const handleSaveApiKey = (e: FormEvent) => {
    e.preventDefault();
    setStoredApiKey(apiKeyDraft);
    setAuthModalOpen(false);
    toast.push("已更新会话 API Key", "success");
    void refreshSidebar();
  };

  const sidebarContent = (
    <div className="flex h-full flex-col">
      {/* Domain filter + search + status chips */}
      <div
        className="space-y-2.5 border-b px-3 py-3"
        style={{ borderColor: "var(--border-subtle)" }}
      >
        <div className="flex items-center justify-between">
          <span
            className="text-[11px] font-semibold uppercase tracking-wider"
            style={{ color: "var(--text-muted)" }}
          >
            工作流 · {filteredWorkflows.length}
          </span>
          <button
            type="button"
            onClick={() => {
              void refreshSidebar();
              if (activeWorkflowId) void refreshActiveWorkflow(activeWorkflowId);
            }}
            className="btn-ghost rounded-md p-1"
            title="刷新列表"
            aria-label="刷新列表"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} />
          </button>
        </div>

        <div className="surface-inset grid grid-cols-3 rounded-xl p-0.5 text-[11px]">
          {[
            { id: "all", label: "全部" },
            { id: "ad_studio", label: "广告" },
            { id: "general", label: "通用" },
          ].map((opt) => (
            <button
              key={opt.id}
              type="button"
              onClick={() => setDomainFilter(opt.id)}
              className="rounded-lg py-1 font-medium transition-colors"
              style={{
                backgroundColor: domainFilter === opt.id ? "var(--bg-surface)" : "transparent",
                color: domainFilter === opt.id ? "var(--text-primary)" : "var(--text-muted)",
                boxShadow: domainFilter === opt.id ? "var(--shadow-sm)" : "none",
              }}
            >
              {opt.label}
            </button>
          ))}
        </div>

        <div className="relative">
          <Search
            className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2"
            style={{ color: "var(--text-muted)" }}
          />
          <input
            type="text"
            value={wfSearch}
            onChange={(e) => setWfSearch(e.target.value)}
            placeholder="搜索目标、品牌或 ID..."
            className="input-field w-full rounded-lg py-1.5 pl-8 pr-2.5 text-xs"
          />
        </div>

        <div className="flex flex-wrap gap-1">
          {[
            { id: "all" as const, label: "全部" },
            { id: "RUNNING" as const, label: "运行中" },
            { id: "WAITING_APPROVAL" as const, label: "待审批" },
            { id: "COMPLETED" as const, label: "已完成" },
            { id: "FAILED" as const, label: "失败" },
          ].map((opt) => {
            const active = statusFilter === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                onClick={() => setStatusFilter(opt.id)}
                className="rounded-md border px-1.5 py-0.5 text-[10px] font-medium transition-colors"
                style={{
                  backgroundColor: active ? "var(--accent-soft)" : "transparent",
                  borderColor: active ? "var(--accent-border)" : "var(--border-subtle)",
                  color: active ? "var(--accent-text)" : "var(--text-muted)",
                }}
              >
                {opt.label}
              </button>
            );
          })}
        </div>
      </div>

      {/* Workflow list */}
      <div className="flex-1 space-y-1.5 overflow-y-auto p-2.5">
        {filteredWorkflows.length === 0 ? (
          <div
            className="rounded-xl border border-dashed p-5 text-center text-xs"
            style={{ borderColor: "var(--border-default)", color: "var(--text-muted)" }}
          >
            {workflows.length === 0 ? "暂无工作流记录，从右侧快捷卡片启动。" : "没有匹配的工作流。"}
          </div>
        ) : (
          filteredWorkflows.map((wf) => {
            const isActive = wf.id === activeWorkflowId && tab !== "memory";
            const hasPending = approvals.some((a) => a.workflow_id === wf.id);
            return (
              <button
                key={wf.id}
                type="button"
                onClick={() => {
                  setActiveWorkflowId(wf.id);
                  if (tab === "memory") setTab("dag");
                  setMobileDrawerOpen(false);
                }}
                className="relative w-full rounded-xl border p-3 text-left transition-all"
                style={{
                  backgroundColor: isActive ? "var(--bg-surface)" : "transparent",
                  borderColor: isActive ? "var(--border-default)" : "transparent",
                  boxShadow: isActive ? "var(--shadow-sm)" : "none",
                }}
              >
                {isActive && (
                  <span
                    className="absolute bottom-3 left-0 top-3 w-[3px] rounded-full"
                    style={{ backgroundColor: "var(--accent)" }}
                  />
                )}
                <div className="flex items-center justify-between gap-2 pl-1">
                  <span className="truncate font-mono text-[10px]" style={{ color: "var(--text-muted)" }}>
                    {wf.domain || "general"}
                    {wf.brand_id ? ` · ${wf.brand_id}` : ""}
                  </span>
                  <div className="flex items-center gap-1">
                    {hasPending && (
                      <span
                        className="h-2 w-2 rounded-full"
                        style={{ backgroundColor: "var(--warn)" }}
                        title="存在待审批节点"
                      />
                    )}
                    <StatusBadge status={wf.status} compact />
                  </div>
                </div>
                <p
                  className="mt-1.5 line-clamp-2 pl-1 text-xs font-medium leading-relaxed"
                  style={{ color: isActive ? "var(--text-primary)" : "var(--text-secondary)" }}
                >
                  {wf.goal}
                </p>
                <div
                  className="num-tabular mt-2 flex items-center justify-between pl-1 font-mono text-[10px]"
                  style={{ color: "var(--text-faint)" }}
                >
                  <span>{wf.created_at.slice(5, 16)}</span>
                  <span>
                    {wf.budget_usd !== null ? `预算 ${formatUsd(wf.budget_usd)}` : "无限预算"}
                  </span>
                </div>
              </button>
            );
          })
        )}
      </div>

      {/* Pinned global workspace shortcuts */}
      <div
        className="space-y-1 border-t p-2.5"
        style={{ borderColor: "var(--border-subtle)" }}
      >
        <button
          type="button"
          onClick={() => {
            setTab("approvals");
            setMobileDrawerOpen(false);
          }}
          className="btn-ghost flex w-full items-center justify-between rounded-xl px-3 py-2 text-xs font-medium"
          style={
            tab === "approvals"
              ? { backgroundColor: "var(--bg-elevated)", color: "var(--text-primary)" }
              : undefined
          }
        >
          <span className="inline-flex items-center gap-2">
            <ShieldAlert
              className="h-3.5 w-3.5"
              style={{ color: approvals.length > 0 ? "var(--warn)" : "var(--text-muted)" }}
            />
            HITL 审批队列
          </span>
          <span
            className="num-tabular rounded-full px-1.5 py-0.5 font-mono text-[10px] font-semibold"
            style={{
              backgroundColor: approvals.length > 0 ? "var(--warn-soft)" : "var(--bg-inset)",
              color: approvals.length > 0 ? "var(--warn-text)" : "var(--text-muted)",
            }}
          >
            {approvals.length}
          </span>
        </button>

        <button
          type="button"
          onClick={() => {
            setTab("memory");
            setMobileDrawerOpen(false);
          }}
          className="btn-ghost flex w-full items-center justify-between rounded-xl px-3 py-2 text-xs font-medium"
          style={
            tab === "memory"
              ? { backgroundColor: "var(--bg-elevated)", color: "var(--text-primary)" }
              : undefined
          }
        >
          <span className="inline-flex items-center gap-2">
            <Database className="h-3.5 w-3.5" style={{ color: "var(--accent-text)" }} />
            品牌记忆 & 红线
          </span>
          {pendingCandidateCount > 0 ? (
            <span
              className="num-tabular rounded-full px-1.5 py-0.5 font-mono text-[10px] font-semibold"
              style={{ backgroundColor: "var(--warn-soft)", color: "var(--warn-text)" }}
            >
              待审 {pendingCandidateCount}
            </span>
          ) : (
            <span className="num-tabular font-mono text-[10px]" style={{ color: "var(--text-faint)" }}>
              {brands.length} 品牌
            </span>
          )}
        </button>
      </div>
    </div>
  );

  return (
    <div
      className="flex h-screen flex-col overflow-hidden"
      style={{ backgroundColor: "var(--bg-canvas)", color: "var(--text-primary)" }}
    >
      {/* Topbar — crisp, calm, single row */}
      <header
        className="surface-shell flex h-14 shrink-0 items-center justify-between border-b px-3 sm:px-4"
        style={{ borderColor: "var(--border-subtle)" }}
      >
        <div className="flex min-w-0 items-center gap-2.5">
          {/* Desktop sidebar toggle */}
          <button
            type="button"
            onClick={() => setSidebarOpen((v) => !v)}
            className="btn-ghost hidden rounded-lg p-1.5 lg:inline-flex"
            title={sidebarOpen ? "收起侧栏" : "展开侧栏"}
            aria-label={sidebarOpen ? "收起侧栏" : "展开侧栏"}
          >
            {sidebarOpen ? (
              <PanelLeftClose className="h-4 w-4" />
            ) : (
              <PanelLeftOpen className="h-4 w-4" />
            )}
          </button>
          {/* Mobile sidebar toggle */}
          <button
            type="button"
            onClick={() => setMobileDrawerOpen(true)}
            className="btn-ghost inline-flex rounded-lg p-1.5 lg:hidden"
            aria-label="打开工作流菜单"
          >
            <PanelLeftOpen className="h-4 w-4" />
          </button>

          {/* Brand mark */}
          <div className="flex items-center gap-2.5">
            <span
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl border"
              style={{
                backgroundColor: "var(--accent-soft)",
                borderColor: "var(--accent-border)",
                color: "var(--accent-text)",
              }}
            >
              <GitBranch className="h-4 w-4" />
            </span>
            <div className="flex items-baseline gap-2">
              <h1 className="text-sm font-bold tracking-tight" style={{ color: "var(--text-primary)" }}>
                ad_studio
              </h1>
              <span
                className="hidden text-xs font-medium sm:inline"
                style={{ color: "var(--text-muted)" }}
              >
                Agent Platform
              </span>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-1.5 sm:gap-2">
          {/* API health pill */}
          <span
            className="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[10px] font-medium"
            style={{
              backgroundColor:
                healthy === true
                  ? "var(--success-soft)"
                  : healthy === false
                    ? "var(--danger-soft)"
                    : "var(--bg-surface)",
              borderColor:
                healthy === true
                  ? "var(--success-border)"
                  : healthy === false
                    ? "var(--danger-border)"
                    : "var(--border-subtle)",
              color:
                healthy === true
                  ? "var(--success-text)"
                  : healthy === false
                    ? "var(--danger-text)"
                    : "var(--text-muted)",
            }}
          >
            <span
              className="h-1.5 w-1.5 rounded-full"
              style={{
                backgroundColor:
                  healthy === true
                    ? "var(--success)"
                    : healthy === false
                      ? "var(--danger)"
                      : "var(--text-faint)",
              }}
            />
            <span className="hidden sm:inline">
              {healthy === true ? "在线" : healthy === false ? "离线" : "检测中"}
            </span>
          </span>

          {/* Cmd+K trigger */}
          <button
            type="button"
            onClick={() => setPaletteOpen(true)}
            className="btn-secondary hidden items-center gap-2 rounded-xl px-2.5 py-1.5 text-xs md:inline-flex"
            style={{ color: "var(--text-muted)" }}
          >
            <Search className="h-3.5 w-3.5" />
            <span>搜索 / 命令</span>
            <kbd
              className="rounded border px-1 py-0.5 font-mono text-[10px]"
              style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-inset)" }}
            >
              ⌘K
            </kbd>
          </button>

          {/* Theme toggle */}
          <button
            type="button"
            onClick={toggleTheme}
            className="btn-secondary rounded-xl p-1.5"
            title={theme === "dark" ? "切换到暖白亮色主题" : "切换到暖炭黑深色主题"}
            aria-label="切换主题"
          >
            {theme === "dark" ? (
              <Sun className="h-4 w-4" style={{ color: "var(--warn)" }} />
            ) : (
              <Moon className="h-4 w-4" style={{ color: "var(--text-secondary)" }} />
            )}
          </button>

          {authState?.auth_enabled && (
            <button
              type="button"
              onClick={() => setAuthModalOpen(true)}
              className="btn-secondary inline-flex items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-xs font-medium"
              style={
                !authState.authenticated
                  ? {
                      borderColor: "var(--danger-border)",
                      backgroundColor: "var(--danger-soft)",
                      color: "var(--danger-text)",
                    }
                  : undefined
              }
            >
              <KeyRound className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">
                {authState.authenticated ? authState.principal?.tenant_id || "已认证" : "输入 Key"}
              </span>
            </button>
          )}

          <div className="hidden items-center gap-1 rounded-xl border px-1.5 py-0.5 md:flex" style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-surface)" }}>
            <select
              value={arenaBrand}
              onChange={(e) => setArenaBrand(e.target.value)}
              className="bg-transparent text-[11px] outline-none"
              style={{ color: "var(--text-secondary)" }}
              aria-label="选择竞技场品牌"
            >
              <option value="brand_lumi">露米护肤</option>
              <option value="brand_vitalpeak">维峰保健品</option>
              <option value="brand_sonicarc">声弧降噪耳机</option>
            </select>
            <button
              type="button"
              disabled={arenaRunning}
              onClick={() => void handleLaunchArena()}
              className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-semibold transition-opacity disabled:opacity-60"
              style={{ backgroundColor: "var(--warn-soft)", color: "var(--warn-text)" }}
            >
              <Swords className="h-3.5 w-3.5" />
              {arenaRunning ? "进化中…" : "启动竞技场"}
            </button>
          </div>

          <button
            type="button"
            onClick={() => openComposerWithPreset(null)}
            className="btn-primary inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-semibold"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>新建</span>
            <span className="hidden sm:inline">Workflow</span>
          </button>
        </div>
      </header>

      {/* Main layout */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Desktop collapsible sidebar */}
        {sidebarOpen && (
          <aside
            className="surface-shell hidden w-72 shrink-0 border-r lg:block"
            style={{ borderColor: "var(--border-subtle)" }}
          >
            {sidebarContent}
          </aside>
        )}

        {/* Mobile sidebar drawer */}
        {mobileDrawerOpen && (
          <div
            className="fixed inset-0 z-40 flex lg:hidden"
            style={{ backgroundColor: "var(--bg-overlay)", backdropFilter: "blur(4px)" }}
            onClick={() => setMobileDrawerOpen(false)}
          >
            <aside
              className="surface-shell h-full w-72 border-r"
              style={{ borderColor: "var(--border-default)", boxShadow: "var(--shadow-lg)" }}
              onClick={(e) => e.stopPropagation()}
            >
              <div
                className="flex h-12 items-center justify-between border-b px-3"
                style={{ borderColor: "var(--border-subtle)" }}
              >
                <span className="text-xs font-semibold">导航菜单</span>
                <button
                  type="button"
                  onClick={() => setMobileDrawerOpen(false)}
                  className="btn-ghost rounded-md p-1"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
              <div className="h-[calc(100%-3rem)]">{sidebarContent}</div>
            </aside>
          </div>
        )}

        {/* Center stage */}
        <main className="studio-ambient flex min-w-0 flex-1 flex-col overflow-hidden p-3 sm:p-4">
          {tab === "memory" ? (
            <div className="flex h-full flex-col gap-3 overflow-hidden">
              {detail && (
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setTab("dag")}
                    className="btn-secondary inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium"
                  >
                    <ArrowLeft className="h-3.5 w-3.5" />
                    返回工作流 {detail.workflow.id.length > 14 ? `${detail.workflow.id.slice(0, 12)}…` : detail.workflow.id}
                  </button>
                </div>
              )}
              <div className="min-h-0 flex-1">
                <BrandMemoryPanel
                  brands={brands}
                  initialBrandId={activeBrandId}
                  onBrandsChanged={() => {
                    void refreshSidebar();
                  }}
                />
              </div>
            </div>
          ) : tab === "evolution" ? (
            <div className="flex h-full flex-col gap-3 overflow-hidden">
              {detail && (
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setTab(detail.workflow.execution_mode === "actor" ? "arena" : "dag")}
                    className="btn-secondary inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium"
                  >
                    <ArrowLeft className="h-3.5 w-3.5" />
                    返回工作流 {detail.workflow.id.length > 14 ? `${detail.workflow.id.slice(0, 12)}…` : detail.workflow.id}
                  </button>
                </div>
              )}
              <div className="min-h-0 flex-1">
                <EvolutionDiffPanel brandId={null} refreshToken={evoRefreshToken} />
              </div>
            </div>
          ) : tab === "approvals" && !detail ? (
            <div className="h-full overflow-hidden">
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
            </div>
          ) : detail ? (
            <>
              {/* Workflow summary header */}
              <div className="surface-card mb-3 rounded-2xl px-4 py-3">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <StatusBadge status={currentStatus} />
                      <span
                        className="rounded-md px-1.5 py-0.5 font-mono text-[11px] font-medium"
                        style={{
                          backgroundColor: "var(--accent-soft)",
                          color: "var(--accent-text)",
                        }}
                      >
                        {detail.workflow.domain || "general"}
                        {detail.workflow.playbook_id ? ` / ${detail.workflow.playbook_id}` : ""}
                      </span>
                      {activeBrandId && (
                        <span
                          className="rounded-md px-1.5 py-0.5 font-mono text-[11px]"
                          style={{
                            backgroundColor: "var(--bg-elevated)",
                            color: "var(--text-secondary)",
                          }}
                        >
                          {activeBrandId}
                        </span>
                      )}
                      <span className="inline-flex items-center gap-1 font-mono text-[10px]" style={{ color: "var(--text-faint)" }}>
                        {detail.workflow.id.length > 14 ? `${detail.workflow.id.slice(0, 12)}…` : detail.workflow.id}
                        <CopyButton
                          text={detail.workflow.id}
                          toastMessage="已复制 Workflow ID"
                          compact
                        />
                      </span>
                      <span
                        className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-mono text-[10px]"
                        style={{
                          color:
                            sseState === "live"
                              ? "var(--success-text)"
                              : sseState === "error"
                                ? "var(--danger-text)"
                                : sseState === "reconnecting" || sseState === "connecting"
                                  ? "var(--warn-text)"
                                  : "var(--text-muted)",
                        }}
                      >
                        {sseState === "live" ? (
                          <Wifi className="h-3 w-3" />
                        ) : sseState === "error" ? (
                          <WifiOff className="h-3 w-3" />
                        ) : (
                          <Radio className="h-3 w-3" />
                        )}
                        {sseState === "live" ? "实时同步" : sseState.toUpperCase()}
                      </span>
                    </div>

                    <button
                      type="button"
                      onClick={() => setGoalExpanded((v) => !v)}
                      className="mt-2 block w-full text-left"
                      title={goalExpanded ? "点击收起目标全文" : "点击展开目标全文"}
                    >
                      <p
                        className={`text-sm font-medium leading-snug ${
                          goalExpanded ? "" : "truncate"
                        }`}
                        style={{ color: "var(--text-primary)" }}
                      >
                        {detail.workflow.goal}
                      </p>
                    </button>
                  </div>

                  {/* Telemetry strip */}
                  <div className="num-tabular flex shrink-0 flex-wrap items-center gap-4 font-mono text-xs sm:gap-5">
                    {totalDagNodes > 0 && (
                      <div className="min-w-[84px]">
                        <div className="flex justify-between text-[10px]" style={{ color: "var(--text-muted)" }}>
                          <span>节点进度</span>
                          <span>
                            {completedDagNodes}/{totalDagNodes}
                          </span>
                        </div>
                        <div
                          className="mt-1 h-1.5 overflow-hidden rounded-full"
                          style={{ backgroundColor: "var(--bg-inset)" }}
                        >
                          <div
                            className="h-full rounded-full transition-[width] duration-300"
                            style={{ width: `${nodeProgressPct}%`, backgroundColor: "var(--accent)" }}
                          />
                        </div>
                      </div>
                    )}

                    <div>
                      <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>
                        总耗时
                      </div>
                      <div className="font-semibold" style={{ color: "var(--text-primary)" }}>
                        {formatMs(trace?.duration_ms)}
                      </div>
                    </div>

                    <div>
                      <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>
                        费用 / 预算
                      </div>
                      <div className="font-semibold" style={{ color: "var(--accent-text)" }}>
                        {formatUsd(cost?.cost_usd)}
                        <span className="font-normal" style={{ color: "var(--text-muted)" }}>
                          {" "}
                          /{" "}
                          {cost?.budget_usd !== null && cost?.budget_usd !== undefined
                            ? formatUsd(cost.budget_usd)
                            : "∞"}
                        </span>
                      </div>
                      {budgetPct !== null && (
                        <div
                          className="mt-1 h-1 overflow-hidden rounded-full"
                          style={{ backgroundColor: "var(--bg-inset)" }}
                        >
                          <div
                            className="h-full rounded-full"
                            style={{
                              width: `${budgetPct}%`,
                              backgroundColor: budgetPct >= 90 ? "var(--danger)" : budgetPct >= 70 ? "var(--warn)" : "var(--success)",
                            }}
                          />
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </div>

              {/* Live Critic–Revise banner */}
              {revisionEvents.length > 0 && (
                <div
                  className="animate-fade-up mb-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3.5 py-2 text-xs"
                  style={{
                    backgroundColor: "var(--warn-soft)",
                    borderColor: "var(--warn-border)",
                    color: "var(--warn-text)",
                  }}
                >
                  <div className="flex items-center gap-2">
                    <RotateCcw className="h-3.5 w-3.5 shrink-0" />
                    <span>
                      审校返修：<strong>{revisionEvents[0].from_node}</strong> →{" "}
                      <strong>{revisionEvents[0].target_node}</strong>（第{" "}
                      {revisionEvents[0].revision_round} 轮
                      {revisionEvents[0].issues_count ? `，${revisionEvents[0].issues_count} 项问题` : ""}
                      {revisionEvents[0].escalated_to_approval ? "，已转人工裁决" : ""}）
                    </span>
                  </div>
                  <span className="num-tabular font-mono text-[10px] opacity-80">
                    {revisionEvents[0].ts}
                  </span>
                </div>
              )}

              {/* Clean underline tab navigation */}
              <div
                className="mb-3 flex items-center gap-1 overflow-x-auto border-b"
                style={{ borderColor: "var(--border-subtle)" }}
                role="tablist"
              >
                {(
                  [
                    {
                      id: "dag",
                      label: detail.workflow.execution_mode === "actor" ? "动态 Actor 图" : "DAG 拓扑",
                      icon: GitBranch,
                    },
                    {
                      id: "arena",
                      label: "竞技场 PK",
                      count: arenaReport?.generations.length,
                      icon: Swords,
                    },
                    {
                      id: "evolution",
                      label: "双轨进化",
                      count: arenaReport?.evolutions.verified_count,
                      icon: GitCompareArrows,
                    },
                    {
                      id: "artifacts",
                      label: "黑板产物 & 合规",
                      count: artifacts.length,
                      icon: Layers,
                    },
                    { id: "trace", label: "Trace & 成本", icon: Activity },
                    {
                      id: "approvals",
                      label: "HITL 审批",
                      count: approvals.length,
                      warn: approvals.length > 0,
                      icon: ShieldAlert,
                    },
                    { id: "output", label: "最终产出", icon: FileText },
                  ] as const
                ).map(({ id, label, icon: Icon, ...rest }) => {
                  const active = tab === id;
                  const count = "count" in rest ? rest.count : undefined;
                  const warn = "warn" in rest ? rest.warn : false;
                  return (
                    <button
                      key={id}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      data-active={active}
                      onClick={() => setTab(id)}
                      className="tab-indicator inline-flex shrink-0 items-center gap-1.5 px-3 py-2 text-xs font-medium transition-colors"
                      style={{
                        color: active ? "var(--text-primary)" : "var(--text-muted)",
                      }}
                    >
                      <Icon
                        className="h-3.5 w-3.5"
                        style={{
                          color: warn
                            ? "var(--warn)"
                            : active
                              ? "var(--accent-text)"
                              : undefined,
                        }}
                      />
                      <span>{label}</span>
                      {count !== undefined && (
                        <span
                          className="num-tabular rounded-full px-1.5 py-0.5 font-mono text-[10px]"
                          style={{
                            backgroundColor: warn ? "var(--warn-soft)" : "var(--bg-elevated)",
                            color: warn ? "var(--warn-text)" : "var(--text-secondary)",
                          }}
                        >
                          {count}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>

              {/* Main content area */}
              <div className="min-h-0 flex-1">
                {tab === "dag" &&
                  (detail.workflow.execution_mode === "actor" || (actorGraph && actorGraph.nodes.length > 0) ? (
                    <ActorTimelineCanvas snapshot={actorGraph} loading={refreshing} />
                  ) : (
                    <DagCanvas
                      dag={detail.workflow.dag}
                      nodeStates={liveNodeStates}
                      traceByNode={traceByNode}
                      criticalPath={trace?.critical_path ?? []}
                      selectedNodeId={selectedNodeId}
                      pendingApprovalNodes={pendingApprovalNodes}
                      onSelectNode={setSelectedNodeId}
                    />
                  ))}
                {tab === "arena" && (
                  <ArenaBracketPanel report={arenaReport} loading={refreshing} />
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
                    onSelectNode={(nodeId) => setSelectedNodeId(nodeId)}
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
                  <div className="surface-card flex h-full flex-col overflow-hidden rounded-2xl">
                    <div
                      className="flex items-center justify-between border-b px-4 py-2.5"
                      style={{ borderColor: "var(--border-subtle)" }}
                    >
                      <span className="text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
                        Workflow 最终产出
                      </span>
                      {detail.workflow.final_output && (
                        <CopyButton
                          text={detail.workflow.final_output}
                          label="复制全文"
                          toastMessage="已复制最终产出"
                        />
                      )}
                    </div>
                    <div className="flex-1 overflow-y-auto p-5">
                      {detail.workflow.final_output ? (
                        <pre
                          className="mx-auto max-w-3xl whitespace-pre-wrap break-words font-sans text-sm leading-7"
                          style={{ color: "var(--text-primary)" }}
                        >
                          {detail.workflow.final_output}
                        </pre>
                      ) : (
                        <div
                          className="flex h-full items-center justify-center text-xs"
                          style={{ color: "var(--text-muted)" }}
                        >
                          尚未生成最终产出（当前状态：{currentStatus}）
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </div>
            </>
          ) : (
            /* Editorial Studio Welcome State */
            <div className="flex h-full flex-col items-center justify-center overflow-y-auto p-4 sm:p-8">
              <div className="animate-fade-up w-full max-w-3xl space-y-8">
                <div className="space-y-3 text-center">
                  <div className="inline-flex items-center gap-2 rounded-full border px-3 py-1 text-[11px] font-medium"
                    style={{
                      backgroundColor: "var(--accent-soft)",
                      borderColor: "var(--accent-border)",
                      color: "var(--accent-text)",
                    }}
                  >
                    <Sparkles className="h-3.5 w-3.5" />
                    多 Agent 广告投放与合规工作台
                  </div>
                  <h2
                    className="text-2xl font-bold tracking-tight sm:text-3xl"
                    style={{ color: "var(--text-primary)" }}
                  >
                    从调研、创意到合规签批，一条画布看清全局
                  </h2>
                  <p
                    className="mx-auto max-w-xl text-sm leading-relaxed"
                    style={{ color: "var(--text-secondary)" }}
                  >
                    内置 <span className="font-mono">ad_studio</span> 行业 SOP、L2 版本化黑板 Diff、
                    L3/L4 品牌隔离记忆与引擎级 HITL 门禁。选择下方模板即可启动，或按{" "}
                    <kbd
                      className="rounded border px-1.5 py-0.5 font-mono text-[11px]"
                      style={{ borderColor: "var(--border-default)", backgroundColor: "var(--bg-surface)" }}
                    >
                      ⌘K
                    </kbd>{" "}
                    唤起命令面板。
                  </p>
                </div>

                <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
                  <button
                    type="button"
                    onClick={() =>
                      openComposerWithPreset({
                        domain: "ad_studio",
                        playbookId: "ad_campaign_full",
                        brandId: "brand_lumi",
                        budgetCny: "50000",
                        budgetUsd: "0.50",
                      })
                    }
                    className="surface-card group flex flex-col rounded-2xl p-4 text-left transition-all hover:-translate-y-0.5 hover:border-[var(--accent-border)] hover:shadow-md"
                  >
                    <span
                      className="mb-3 flex h-9 w-9 items-center justify-center rounded-xl border"
                      style={{
                        backgroundColor: "var(--accent-soft)",
                        borderColor: "var(--accent-border)",
                        color: "var(--accent-text)",
                      }}
                    >
                      <GitBranch className="h-4 w-4" />
                    </span>
                    <div className="text-sm font-semibold" style={{ color: "var(--text-primary)" }}>
                      露米双11 整合全案
                    </div>
                    <p className="mt-1 flex-1 text-xs leading-relaxed" style={{ color: "var(--text-muted)" }}>
                      5 节点闭环：竞品调研 ∥ 预算测算 → 创意 ⇄ 合规审校 → HITL 投放。
                    </p>
                    <span
                      className="mt-3 inline-flex items-center gap-1 text-xs font-medium"
                      style={{ color: "var(--accent-text)" }}
                    >
                      使用模板
                      <ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" />
                    </span>
                  </button>

                  <button
                    type="button"
                    onClick={() =>
                      openComposerWithPreset({
                        domain: "ad_studio",
                        playbookId: "ad_creative_compliance_fast",
                        brandId: "brand_lumi",
                        budgetCny: "30000",
                        budgetUsd: "0.25",
                        goal: "为露米敏感肌修护精华快速产出小红书种草笔记与抖音短视频口播脚本，严格引用已登记功效报告并执行广告法与品牌红线审校。",
                      })
                    }
                    className="surface-card group flex flex-col rounded-2xl p-4 text-left transition-all hover:-translate-y-0.5 hover:border-[var(--info-border)] hover:shadow-md"
                  >
                    <span
                      className="mb-3 flex h-9 w-9 items-center justify-center rounded-xl border"
                      style={{
                        backgroundColor: "var(--info-soft)",
                        borderColor: "var(--info-border)",
                        color: "var(--info-text)",
                      }}
                    >
                      <Layers className="h-4 w-4" />
                    </span>
                    <div className="text-sm font-semibold" style={{ color: "var(--text-primary)" }}>
                      快速创意 + 合规闭环
                    </div>
                    <p className="mt-1 flex-1 text-xs leading-relaxed" style={{ color: "var(--text-muted)" }}>
                      轻量生成小红书与抖音文案，自动执行确定性广告法扫描与版本 Diff。
                    </p>
                    <span
                      className="mt-3 inline-flex items-center gap-1 text-xs font-medium"
                      style={{ color: "var(--info-text)" }}
                    >
                      快速发起
                      <ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" />
                    </span>
                  </button>

                  <button
                    type="button"
                    disabled={seedingDemo}
                    onClick={() => void handleSeedDemo()}
                    className="surface-card group flex flex-col rounded-2xl p-4 text-left transition-all hover:-translate-y-0.5 hover:border-[var(--warn-border)] hover:shadow-md disabled:opacity-60"
                  >
                    <span
                      className="mb-3 flex h-9 w-9 items-center justify-center rounded-xl border"
                      style={{
                        backgroundColor: "var(--warn-soft)",
                        borderColor: "var(--warn-border)",
                        color: "var(--warn-text)",
                      }}
                    >
                      <Database className="h-4 w-4" />
                    </span>
                    <div className="text-sm font-semibold" style={{ color: "var(--text-primary)" }}>
                      {seedingDemo ? "正在初始化..." : "初始化露米演示档案"}
                    </div>
                    <p className="mt-1 flex-1 text-xs leading-relaxed" style={{ color: "var(--text-muted)" }}>
                      一键写入 L3 品牌调性、功效资质与禁用词红线，立即体验跨品牌隔离。
                    </p>
                    <span
                      className="mt-3 inline-flex items-center gap-1 text-xs font-medium"
                      style={{ color: "var(--warn-text)" }}
                    >
                      初始化并查看
                      <ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" />
                    </span>
                  </button>
                </div>

                <div className="flex flex-wrap items-center justify-center gap-4 text-xs" style={{ color: "var(--text-muted)" }}>
                  <button
                    type="button"
                    onClick={() => setTab("memory")}
                    className="underline decoration-dotted underline-offset-4 hover:text-[var(--text-primary)]"
                  >
                    管理品牌记忆与红线规则 ({brands.length} 品牌)
                  </button>
                  <span>·</span>
                  <button
                    type="button"
                    onClick={() => setTab("approvals")}
                    className="underline decoration-dotted underline-offset-4 hover:text-[var(--text-primary)]"
                  >
                    查看 HITL 审批队列 ({approvals.length} 待审)
                  </button>
                </div>
              </div>
            </div>
          )}
        </main>

        {/* Desktop docked NodeInspector — appears smoothly only when a node is selected */}
        {selectedNodeId && tab !== "memory" && (
          <div className="hidden w-[396px] shrink-0 p-3 pl-0 2xl:block">
            <NodeInspector
              spec={selectedSpec}
              allSpecs={detail?.workflow.dag?.nodes ?? []}
              state={liveNodeStates[selectedNodeId] ?? null}
              nodeTasks={selectedNodeTasks}
              traceSummary={traceByNode[selectedNodeId]}
              onClose={() => setSelectedNodeId(null)}
              onSelectNeighbor={(id) => setSelectedNodeId(id)}
              onTaskCancelled={() => {
                if (activeWorkflowId) void refreshActiveWorkflow(activeWorkflowId);
              }}
            />
          </div>
        )}
      </div>

      {/* Tablet/Laptop/Mobile slide-over NodeInspector drawer (< 1536px) */}
      {selectedNodeId && tab !== "memory" && (
        <div
          className="fixed inset-0 z-40 flex justify-end 2xl:hidden"
          style={{ backgroundColor: "var(--bg-overlay)", backdropFilter: "blur(3px)" }}
          onClick={() => setSelectedNodeId(null)}
        >
          <div
            className="h-full w-full max-w-md p-3"
            onClick={(e) => e.stopPropagation()}
          >
            <NodeInspector
              spec={selectedSpec}
              allSpecs={detail?.workflow.dag?.nodes ?? []}
              state={liveNodeStates[selectedNodeId] ?? null}
              nodeTasks={selectedNodeTasks}
              traceSummary={traceByNode[selectedNodeId]}
              onClose={() => setSelectedNodeId(null)}
              onSelectNeighbor={(id) => setSelectedNodeId(id)}
              onTaskCancelled={() => {
                if (activeWorkflowId) void refreshActiveWorkflow(activeWorkflowId);
              }}
            />
          </div>
        </div>
      )}

      <WorkflowComposer
        open={composerOpen}
        brands={brands}
        initialPreset={composerPreset}
        onClose={() => setComposerOpen(false)}
        onCreated={(wfId) => {
          setActiveWorkflowId(wfId);
          setTab("dag");
          void refreshSidebar();
        }}
      />

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        workflows={workflows}
        dagNodes={(detail?.workflow.dag?.nodes ?? []).map((n) => ({
          id: n.id,
          description: n.description,
        }))}
        theme={theme}
        approvalsCount={approvals.length}
        onToggleTheme={toggleTheme}
        onNewWorkflow={() => openComposerWithPreset(null)}
        onSelectTab={(nextTab) => setTab(nextTab)}
        onSelectWorkflow={(wfId) => {
          setActiveWorkflowId(wfId);
          if (tab === "memory") setTab("dag");
        }}
        onSelectNode={(nodeId) => setSelectedNodeId(nodeId)}
        onSeedDemo={() => void handleSeedDemo()}
      />

      {/* Optional API Key modal (only when backend enables API_AUTH_KEYS) */}
      {authModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          style={{ backgroundColor: "var(--bg-overlay)", backdropFilter: "blur(6px)" }}
        >
          <form
            onSubmit={handleSaveApiKey}
            className="animate-modal-in w-full max-w-md space-y-4 rounded-2xl border p-5"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-default)",
              boxShadow: "var(--shadow-lg)",
            }}
          >
            <div className="flex items-center gap-2 text-sm font-semibold" style={{ color: "var(--text-primary)" }}>
              <KeyRound className="h-4 w-4" style={{ color: "var(--accent-text)" }} />
              工作台 API Key 鉴权
            </div>
            <p className="text-xs leading-relaxed" style={{ color: "var(--text-secondary)" }}>
              服务端已启用租户鉴权（API_AUTH_KEYS）。请输入授权 Key（仅存于当前浏览器会话 sessionStorage）。
            </p>
            <input
              type="password"
              value={apiKeyDraft}
              onChange={(e) => setApiKeyDraft(e.target.value)}
              placeholder="输入 X-API-Key..."
              className="input-field w-full rounded-xl px-3 py-2 font-mono text-sm"
            />
            <div className="flex justify-end gap-2">
              {authState?.authenticated && (
                <button
                  type="button"
                  onClick={() => setAuthModalOpen(false)}
                  className="btn-secondary rounded-xl px-3 py-1.5 text-xs"
                >
                  关闭
                </button>
              )}
              <button
                type="submit"
                className="btn-primary rounded-xl px-4 py-1.5 text-xs font-semibold"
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
