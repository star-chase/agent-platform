import { useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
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
import { RoleBadge, StatusBadge, formatMs, formatTokens, formatUsd } from "./StatusBadge";

interface NodeInspectorProps {
  spec: DagNodeSpec | null;
  state: MergedNodeState | null;
  nodeTasks: TaskRecord[];
  traceSummary?: TraceNodeSummary;
  onClose: () => void;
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

function StepCard({ step }: { step: StepRecord }) {
  const [expanded, setExpanded] = useState(step.type !== "tool_call");
  const durationMs = computeStepDurationMs(step);
  const isTruncated = (step.observation ?? "").includes("read_tool_output(");

  const icon =
    step.type === "tool_call" ? (
      <Terminal className="h-3.5 w-3.5 text-cyan-400" />
    ) : step.type === "approval_request" ? (
      <ShieldAlert className="h-3.5 w-3.5 text-amber-400" />
    ) : (
      <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
    );

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/70">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left hover:bg-slate-800/50"
      >
        <div className="flex min-w-0 items-center gap-2">
          {expanded ? (
            <ChevronDown className="h-3.5 w-3.5 shrink-0 text-slate-500" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 shrink-0 text-slate-500" />
          )}
          {icon}
          <span className="font-mono text-xs font-medium text-slate-200">
            #{step.iteration}
          </span>
          <span className="truncate font-mono text-xs text-slate-300">
            {step.tool_name || step.type}
          </span>
          {isTruncated && (
            <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">
              截断/回读
            </span>
          )}
        </div>
        <span className="shrink-0 font-mono text-[11px] text-slate-500">
          {formatMs(durationMs)}
        </span>
      </button>

      {expanded && (
        <div className="space-y-2 border-t border-slate-800/80 px-3 py-2.5 text-xs">
          {step.tool_args !== null && step.tool_args !== undefined && (
            <div>
              <div className="mb-1 text-[10px] font-medium uppercase tracking-wider text-slate-500">
                Tool Arguments
              </div>
              <pre className="max-h-40 overflow-auto rounded bg-slate-950 p-2 font-mono text-[11px] text-cyan-200/90">
                {JSON.stringify(step.tool_args, null, 2)}
              </pre>
            </div>
          )}
          {step.observation && (
            <div>
              <div className="mb-1 text-[10px] font-medium uppercase tracking-wider text-slate-500">
                {step.type === "final_answer" ? "Final Answer" : "Observation"}
              </div>
              <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded bg-slate-950 p-2 font-mono text-[11px] leading-relaxed text-slate-200">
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
  state,
  nodeTasks,
  traceSummary,
  onClose,
  onTaskCancelled,
}: NodeInspectorProps) {
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [detail, setDetail] = useState<TaskDetailResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const latestTask = nodeTasks.length > 0 ? nodeTasks[nodeTasks.length - 1] : null;
  const activeTaskId =
    selectedTaskId && nodeTasks.some((t) => t.id === selectedTaskId)
      ? selectedTaskId
      : latestTask?.id ?? state?.latest_task_id ?? null;

  useEffect(() => {
    setSelectedTaskId(latestTask?.id ?? null);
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

  if (!spec) {
    return (
      <aside className="flex h-full flex-col items-center justify-center rounded-xl border border-slate-800/80 bg-slate-900/40 p-6 text-center text-xs text-slate-500">
        <Cpu className="mb-2 h-7 w-7 text-slate-700" />
        <p className="font-medium text-slate-400">节点详情面板</p>
        <p className="mt-1 leading-relaxed">
          点击左侧 DAG 中的任意节点，查看角色配置、重试记录、工具入参/出参与步骤延迟。
        </p>
      </aside>
    );
  }

  const currentTask = detail?.task ?? nodeTasks.find((t) => t.id === activeTaskId) ?? null;
  const canCancel = currentTask ? ACTIVE_TASK_STATUSES.has(currentTask.status) : false;

  const handleCancel = async () => {
    if (!currentTask) return;
    setCancelling(true);
    setError(null);
    try {
      await cancelTask(currentTask.id);
      onTaskCancelled();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCancelling(false);
    }
  };

  return (
    <aside className="flex h-full flex-col overflow-hidden rounded-xl border border-slate-800 bg-slate-900/70">
      <div className="flex items-start justify-between gap-2 border-b border-slate-800 px-4 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h3 className="truncate font-mono text-sm font-semibold text-slate-100">
              {spec.id}
            </h3>
            <RoleBadge role={spec.agent_type} />
          </div>
          <div className="mt-1.5 flex items-center gap-2">
            <StatusBadge status={state?.status ?? "UNSCHEDULED"} compact />
            {spec.requires_approval && (
              <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">
                静态审批门控
              </span>
            )}
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded-md p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
          aria-label="关闭节点面板"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="flex-1 space-y-4 overflow-y-auto px-4 py-3 text-xs">
        <div>
          <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
            节点任务描述
          </div>
          <p className="leading-relaxed text-slate-300">{spec.description}</p>
          {spec.depends_on && spec.depends_on.length > 0 && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              <span className="text-[10px] text-slate-500">上游依赖：</span>
              {spec.depends_on.map((dep) => (
                <span
                  key={dep}
                  className="rounded border border-slate-700 bg-slate-800/80 px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
                >
                  {dep}
                </span>
              ))}
            </div>
          )}
        </div>

        {traceSummary && (
          <div className="grid grid-cols-3 gap-2 rounded-lg border border-slate-800 bg-slate-950/60 p-2.5 font-mono">
            <div>
              <div className="text-[10px] text-slate-500">墙钟 / LLM</div>
              <div className="mt-0.5 text-xs text-slate-200">
                {formatMs(traceSummary.duration_ms)} / {formatMs(traceSummary.llm_ms)}
              </div>
            </div>
            <div>
              <div className="text-[10px] text-slate-500">Tokens</div>
              <div className="mt-0.5 text-xs text-slate-200">
                {formatTokens(traceSummary.input_tokens + traceSummary.output_tokens)}
              </div>
            </div>
            <div>
              <div className="text-[10px] text-slate-500">成本</div>
              <div className="mt-0.5 text-xs text-emerald-300">
                {formatUsd(traceSummary.cost_usd)}
              </div>
            </div>
          </div>
        )}

        {nodeTasks.length > 1 && (
          <div>
            <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              尝试历史（含节点级重试）
            </div>
            <div className="flex flex-wrap gap-1.5">
              {nodeTasks.map((t, idx) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setSelectedTaskId(t.id)}
                  className={`rounded-md border px-2 py-1 font-mono text-[11px] transition ${
                    activeTaskId === t.id
                      ? "border-indigo-400 bg-indigo-500/20 text-indigo-200"
                      : "border-slate-800 bg-slate-950 text-slate-400 hover:border-slate-700"
                  }`}
                >
                  Attempt #{idx + 1} · {t.status}
                </button>
              ))}
            </div>
          </div>
        )}

        {canCancel && (
          <button
            type="button"
            disabled={cancelling}
            onClick={handleCancel}
            className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-300 transition hover:bg-rose-500/20 disabled:opacity-50"
          >
            <Square className="h-3.5 w-3.5" />
            {cancelling ? "正在发送协作取消信号..." : "协作取消该节点任务"}
          </button>
        )}

        {error && (
          <div className="flex items-start gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 p-2.5 text-rose-200">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        <div>
          <div className="mb-2 flex items-center justify-between">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              执行轨迹 Steps（{detail?.steps.length ?? 0}）
            </span>
            {loading && (
              <span className="inline-flex items-center gap-1 text-[11px] text-slate-400">
                <Clock className="h-3 w-3 animate-spin" />
                加载中
              </span>
            )}
          </div>

          {!activeTaskId ? (
            <div className="rounded-lg border border-dashed border-slate-800 p-4 text-center text-slate-500">
              该节点尚未派发，等待上游完成。
            </div>
          ) : detail && detail.steps.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-800 p-4 text-center text-slate-500">
              暂无落库步骤（状态：{detail.task.status}）
            </div>
          ) : (
            <div className="space-y-2">
              {detail?.steps.map((step) => <StepCard key={step.id} step={step} />)}
            </div>
          )}
        </div>
      </div>
    </aside>
  );
}
