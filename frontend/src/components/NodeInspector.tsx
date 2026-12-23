import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  Cpu,
  ShieldAlert,
  Square,
  Terminal,
  X,
} from "lucide-react";
import { cancelTask, getTaskDetail } from "../api/client";
import type {
  DagNodeSpec,
  MergedNodeState,
  StepRecord,
  TaskDetailResponse,
  TaskRecord,
  TraceNodeSummary,
} from "../types/api";
import { CopyButton } from "./CopyButton";
import { getRoleMeta, RoleBadge, StatusBadge, formatMs, formatTokens, formatUsd } from "./StatusBadge";
import { useToast } from "./Toast";

interface NodeInspectorProps {
  spec: DagNodeSpec | null;
  allSpecs: DagNodeSpec[];
  state: MergedNodeState | null;
  nodeTasks: TaskRecord[];
  traceSummary?: TraceNodeSummary;
  onClose: () => void;
  onSelectNeighbor?: (nodeId: string) => void;
  onTaskCancelled: () => void;
}

const ACTIVE_TASK_STATUSES = new Set(["PENDING", "RUNNING", "WAITING_APPROVAL"]);

function computeStepDurationMs(step: StepRecord): number | null {
  if (!step.started_at || !step.finished_at) return null;
  const start = Date.parse(step.started_at.replace(" ", "T") + "Z");
  const end = Date.parse(step.finished_at.replace(" ", "T") + "Z");
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) return null;
  return end - start;
}

function StepCard({
  step,
  forceExpanded,
}: {
  step: StepRecord;
  forceExpanded: boolean | null;
}) {
  const [expanded, setExpanded] = useState(step.type !== "tool_call");
  const durationMs = computeStepDurationMs(step);
  const isTruncated = (step.observation ?? "").includes("read_tool_output(");

  useEffect(() => {
    if (forceExpanded !== null) {
      setExpanded(forceExpanded);
    }
  }, [forceExpanded]);

  const icon =
    step.type === "tool_call" ? (
      <Terminal className="h-3.5 w-3.5 shrink-0" style={{ color: "var(--info)" }} />
    ) : step.type === "approval_request" ? (
      <ShieldAlert className="h-3.5 w-3.5 shrink-0" style={{ color: "var(--warn)" }} />
    ) : (
      <CheckCircle2 className="h-3.5 w-3.5 shrink-0" style={{ color: "var(--success)" }} />
    );

  const argsText =
    step.tool_args !== null && step.tool_args !== undefined
      ? JSON.stringify(step.tool_args, null, 2)
      : "";

  return (
    <div
      className="overflow-hidden rounded-xl border transition-colors"
      style={{
        backgroundColor: "var(--bg-surface)",
        borderColor: expanded ? "var(--border-default)" : "var(--border-subtle)",
      }}
    >
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="btn-ghost flex w-full items-center justify-between gap-2 px-3 py-2 text-left"
      >
        <div className="flex min-w-0 items-center gap-2">
          {expanded ? (
            <ChevronDown className="h-3.5 w-3.5 shrink-0" style={{ color: "var(--text-muted)" }} />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 shrink-0" style={{ color: "var(--text-muted)" }} />
          )}
          {icon}
          <span
            className="num-tabular font-mono text-[11px] font-semibold"
            style={{ color: "var(--text-muted)" }}
          >
            #{step.iteration}
          </span>
          <span
            className="truncate font-mono text-xs font-medium"
            style={{ color: "var(--text-primary)" }}
          >
            {step.tool_name || step.type}
          </span>
          {isTruncated && (
            <span
              className="shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-medium"
              style={{
                backgroundColor: "var(--warn-soft)",
                borderColor: "var(--warn-border)",
                color: "var(--warn-text)",
              }}
            >
              回读
            </span>
          )}
        </div>
        <span
          className="num-tabular shrink-0 font-mono text-[10px]"
          style={{ color: "var(--text-muted)" }}
        >
          {formatMs(durationMs)}
        </span>
      </button>

      {expanded && (
        <div
          className="space-y-2.5 border-t px-3 py-2.5 text-xs"
          style={{ borderColor: "var(--border-subtle)" }}
        >
          {argsText && (
            <div>
              <div className="mb-1 flex items-center justify-between">
                <span
                  className="text-[10px] font-semibold uppercase tracking-wider"
                  style={{ color: "var(--text-muted)" }}
                >
                  参数输入
                </span>
                <CopyButton text={argsText} toastMessage="已复制工具参数" compact />
              </div>
              <pre
                className="surface-inset max-h-40 overflow-auto rounded-lg p-2.5 font-mono text-[11px] leading-relaxed"
                style={{ color: "var(--info-text)" }}
              >
                {argsText}
              </pre>
            </div>
          )}
          {step.observation && (
            <div>
              <div className="mb-1 flex items-center justify-between">
                <span
                  className="text-[10px] font-semibold uppercase tracking-wider"
                  style={{ color: "var(--text-muted)" }}
                >
                  {step.type === "final_answer" ? "最终输出" : "执行观察"}
                </span>
                <CopyButton text={step.observation} toastMessage="已复制步骤输出" compact />
              </div>
              <pre
                className="surface-inset max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-lg p-2.5 font-mono text-[11px] leading-relaxed"
                style={{ color: "var(--text-primary)" }}
              >
                {step.observation}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function NodeInspector({
  spec,
  allSpecs,
  state,
  nodeTasks,
  traceSummary,
  onClose,
  onSelectNeighbor,
  onTaskCancelled,
}: NodeInspectorProps) {
  const toast = useToast();
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [detail, setDetail] = useState<TaskDetailResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [stepFilter, setStepFilter] = useState<"all" | "tool_call" | "approval_request" | "final_answer">("all");
  const [forceExpanded, setForceExpanded] = useState<boolean | null>(null);

  const latestTask = nodeTasks.length > 0 ? nodeTasks[nodeTasks.length - 1] : null;
  const activeTaskId =
    selectedTaskId && nodeTasks.some((t) => t.id === selectedTaskId)
      ? selectedTaskId
      : latestTask?.id ?? state?.latest_task_id ?? null;

  useEffect(() => {
    setSelectedTaskId(latestTask?.id ?? null);
    setStepFilter("all");
    setForceExpanded(null);
  }, [spec?.id, latestTask?.id]);

  useEffect(() => {
    if (!activeTaskId) {
      setDetail(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    getTaskDetail(activeTaskId)
      .then((res) => {
        if (!cancelled) setDetail(res);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeTaskId, state?.status, state?.attempt]);

  const downstream = useMemo(() => {
    if (!spec) return [];
    return allSpecs.filter((n) => (n.depends_on ?? []).includes(spec.id)).map((n) => n.id);
  }, [allSpecs, spec]);

  const filteredSteps = useMemo(() => {
    const steps = detail?.steps ?? [];
    if (stepFilter === "all") return steps;
    return steps.filter((s) => s.type === stepFilter);
  }, [detail, stepFilter]);

  if (!spec) {
    return (
      <aside
        className="flex h-full flex-col items-center justify-center rounded-2xl border border-dashed p-6 text-center text-xs"
        style={{
          borderColor: "var(--border-default)",
          backgroundColor: "var(--bg-surface)",
          color: "var(--text-muted)",
        }}
      >
        <Cpu className="mb-2.5 h-7 w-7 opacity-40" />
        <p className="font-medium" style={{ color: "var(--text-secondary)" }}>
          节点详情抽屉
        </p>
        <p className="mt-1 leading-relaxed">
          点击任意 DAG 节点或瀑布流行，查看角色配置、上下游依赖、重试历史与工具调用步骤。
        </p>
      </aside>
    );
  }

  const currentTask = detail?.task ?? nodeTasks.find((t) => t.id === activeTaskId) ?? null;
  const canCancel = currentTask ? ACTIVE_TASK_STATUSES.has(currentTask.status) : false;
  const roleMeta = getRoleMeta(spec.agent_type);
  const RoleIcon = roleMeta.icon;
  const llmPct =
    traceSummary && traceSummary.duration_ms > 0
      ? Math.min(100, Math.round((traceSummary.llm_ms / traceSummary.duration_ms) * 100))
      : 0;

  const handleCancel = async () => {
    if (!currentTask) return;
    setCancelling(true);
    setError(null);
    try {
      await cancelTask(currentTask.id);
      toast.push(`已向节点 ${spec.id} 发送协作取消信号`, "warning");
      onTaskCancelled();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(msg);
      toast.push(msg, "error");
    } finally {
      setCancelling(false);
    }
  };

  return (
    <aside
      className="animate-drawer-right flex h-full flex-col overflow-hidden rounded-2xl border"
      style={{
        backgroundColor: "var(--bg-shell)",
        borderColor: "var(--border-default)",
        boxShadow: "var(--shadow-lg)",
      }}
    >
      {/* Header */}
      <div
        className="flex items-start justify-between gap-2 border-b px-4 py-3.5"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-subtle)",
        }}
      >
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border"
              style={{
                backgroundColor: roleMeta.bg,
                borderColor: roleMeta.border,
                color: roleMeta.text,
              }}
            >
              <RoleIcon className="h-3.5 w-3.5" />
            </span>
            <h3
              className="truncate font-mono text-sm font-semibold"
              style={{ color: "var(--text-primary)" }}
            >
              {spec.id}
            </h3>
            <CopyButton text={spec.id} toastMessage={`已复制节点 ID: ${spec.id}`} compact />
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            <StatusBadge status={state?.status ?? "UNSCHEDULED"} compact />
            <RoleBadge role={spec.agent_type} codeOnly showIcon={false} />
            {spec.requires_approval && (
              <span
                className="rounded-md border px-1.5 py-0.5 text-[10px] font-medium"
                style={{
                  backgroundColor: "var(--warn-soft)",
                  borderColor: "var(--warn-border)",
                  color: "var(--warn-text)",
                }}
              >
                审批门控
              </span>
            )}
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="btn-ghost rounded-lg p-1.5"
          aria-label="关闭节点面板"
          title="关闭 (Esc)"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Scrollable Body */}
      <div className="flex-1 space-y-4 overflow-y-auto px-4 py-3.5 text-xs">
        {/* Description & neighbor jumps */}
        <div className="space-y-2.5">
          <div
            className="text-[10px] font-semibold uppercase tracking-wider"
            style={{ color: "var(--text-muted)" }}
          >
            任务描述
          </div>
          <p className="leading-relaxed" style={{ color: "var(--text-secondary)" }}>
            {spec.description}
          </p>

          {((spec.depends_on && spec.depends_on.length > 0) || downstream.length > 0) && (
            <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
              {(spec.depends_on ?? []).map((dep) => (
                <button
                  key={`up-${dep}`}
                  type="button"
                  onClick={() => onSelectNeighbor?.(dep)}
                  className="btn-secondary inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-mono text-[10px]"
                  title="跳转到上游节点"
                >
                  <span style={{ color: "var(--text-muted)" }}>↑</span>
                  {dep}
                </button>
              ))}
              {spec.depends_on && spec.depends_on.length > 0 && downstream.length > 0 && (
                <ArrowRight className="h-3 w-3" style={{ color: "var(--text-faint)" }} />
              )}
              {downstream.map((dn) => (
                <button
                  key={`dn-${dn}`}
                  type="button"
                  onClick={() => onSelectNeighbor?.(dn)}
                  className="btn-secondary inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-mono text-[10px]"
                  title="跳转到下游节点"
                >
                  <span style={{ color: "var(--accent-text)" }}>↓</span>
                  {dn}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Metrics strip */}
        {traceSummary && (
          <div
            className="space-y-2.5 rounded-xl border p-3"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-subtle)",
            }}
          >
            <div className="num-tabular grid grid-cols-3 gap-2 font-mono">
              <div>
                <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>
                  总耗时
                </div>
                <div className="mt-0.5 text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
                  {formatMs(traceSummary.duration_ms)}
                </div>
              </div>
              <div>
                <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>
                  Tokens
                </div>
                <div className="mt-0.5 text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
                  {formatTokens(traceSummary.input_tokens + traceSummary.output_tokens)}
                </div>
              </div>
              <div>
                <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>
                  成本
                </div>
                <div className="mt-0.5 text-xs font-semibold" style={{ color: "var(--accent-text)" }}>
                  {formatUsd(traceSummary.cost_usd)}
                </div>
              </div>
            </div>
            <div>
              <div className="mb-1 flex justify-between font-mono text-[10px]" style={{ color: "var(--text-muted)" }}>
                <span>LLM 占比 {llmPct}% ({formatMs(traceSummary.llm_ms)})</span>
                <span>工具/等待 {100 - llmPct}%</span>
              </div>
              <div
                className="flex h-1.5 w-full overflow-hidden rounded-full"
                style={{ backgroundColor: "var(--bg-inset)" }}
              >
                <div
                  style={{ width: `${llmPct}%`, backgroundColor: "var(--info)" }}
                  className="h-full transition-[width] duration-300"
                />
                <div
                  style={{ width: `${Math.max(0, 100 - llmPct)}%`, backgroundColor: "var(--accent-border)" }}
                  className="h-full"
                />
              </div>
            </div>
          </div>
        )}

        {/* Attempt switcher */}
        {nodeTasks.length > 1 && (
          <div>
            <div
              className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider"
              style={{ color: "var(--text-muted)" }}
            >
              尝试历史（{nodeTasks.length} 次）
            </div>
            <div className="flex flex-wrap gap-1.5">
              {nodeTasks.map((t, idx) => {
                const isActive = activeTaskId === t.id;
                return (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => setSelectedTaskId(t.id)}
                    className="rounded-lg border px-2 py-1 font-mono text-[11px] font-medium transition-colors"
                    style={{
                      backgroundColor: isActive ? "var(--accent-soft)" : "var(--bg-surface)",
                      borderColor: isActive ? "var(--accent-border)" : "var(--border-subtle)",
                      color: isActive ? "var(--accent-text)" : "var(--text-secondary)",
                    }}
                  >
                    #{idx + 1} · {t.status}
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {canCancel && (
          <button
            type="button"
            disabled={cancelling}
            onClick={() => void handleCancel()}
            className="flex w-full items-center justify-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-medium transition-colors disabled:opacity-50"
            style={{
              backgroundColor: "var(--danger-soft)",
              borderColor: "var(--danger-border)",
              color: "var(--danger-text)",
            }}
          >
            <Square className="h-3.5 w-3.5" />
            {cancelling ? "正在发送取消信号..." : "协作取消该节点任务"}
          </button>
        )}

        {error && (
          <div
            className="flex items-start gap-2 rounded-xl border p-2.5 text-xs"
            style={{
              backgroundColor: "var(--danger-soft)",
              borderColor: "var(--danger-border)",
              color: "var(--danger-text)",
            }}
          >
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {/* Steps timeline */}
        <div>
          <div className="mb-2 flex items-center justify-between gap-2">
            <span
              className="text-[10px] font-semibold uppercase tracking-wider"
              style={{ color: "var(--text-muted)" }}
            >
              执行轨迹 ({filteredSteps.length}/{detail?.steps.length ?? 0})
            </span>
            {detail && detail.steps.length > 0 && (
              <div className="flex items-center gap-0.5">
                <button
                  type="button"
                  onClick={() => setForceExpanded(true)}
                  className="btn-ghost rounded p-1"
                  title="全部展开"
                >
                  <ChevronsUpDown className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setForceExpanded(false)}
                  className="btn-ghost rounded p-1"
                  title="全部折叠"
                >
                  <ChevronsDownUp className="h-3.5 w-3.5" />
                </button>
              </div>
            )}
          </div>

          {detail && detail.steps.length > 0 && (
            <div className="mb-2.5 flex flex-wrap gap-1">
              {[
                { id: "all" as const, label: "全部" },
                { id: "tool_call" as const, label: "工具" },
                { id: "approval_request" as const, label: "审批" },
                { id: "final_answer" as const, label: "结论" },
              ].map((opt) => {
                const active = stepFilter === opt.id;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setStepFilter(opt.id)}
                    className="rounded-md border px-2 py-0.5 text-[10px] font-medium transition-colors"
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
          )}

          {loading ? (
            <div className="space-y-2">
              {[1, 2, 3].map((i) => (
                <div
                  key={i}
                  className="h-10 animate-pulse rounded-xl border"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-subtle)",
                  }}
                />
              ))}
            </div>
          ) : !activeTaskId ? (
            <div
              className="rounded-xl border border-dashed p-5 text-center"
              style={{ borderColor: "var(--border-default)", color: "var(--text-muted)" }}
            >
              该节点尚未派发，等待上游完成。
            </div>
          ) : detail && detail.steps.length === 0 ? (
            <div
              className="rounded-xl border border-dashed p-5 text-center"
              style={{ borderColor: "var(--border-default)", color: "var(--text-muted)" }}
            >
              暂无落库步骤（当前状态：{detail.task.status}）
            </div>
          ) : filteredSteps.length === 0 ? (
            <div
              className="rounded-xl border border-dashed p-4 text-center"
              style={{ borderColor: "var(--border-default)", color: "var(--text-muted)" }}
            >
              当前筛选条件下无步骤记录。
            </div>
          ) : (
            <div className="space-y-2">
              {filteredSteps.map((step) => (
                <StepCard key={step.id} step={step} forceExpanded={forceExpanded} />
              ))}
            </div>
          )}
        </div>
      </div>
    </aside>
  );
}
