import { Activity, Coins, Flame, Gauge, Zap } from "lucide-react";
import type { WorkflowCostReport, WorkflowTrace } from "../types/api";
import { StatusBadge, formatMs, formatTokens, formatUsd } from "./StatusBadge";

interface TraceWaterfallProps {
  trace: WorkflowTrace | null;
  cost: WorkflowCostReport | null;
  onSelectNode: (nodeId: string) => void;
}

function parseUtcMs(ts: string | null): number | null {
  if (!ts) return null;
  const parsed = Date.parse(ts.replace(" ", "T") + "Z");
  return Number.isNaN(parsed) ? null : parsed;
}

export function TraceWaterfall({ trace, cost, onSelectNode }: TraceWaterfallProps) {
  const budget = cost?.budget_usd ?? null;
  const spent = cost?.cost_usd ?? trace?.total_cost_usd ?? 0;
  const gateUsd = budget !== null ? budget * 0.9 : null;
  const pct = budget && budget > 0 ? Math.min(100, (spent / budget) * 100) : 0;
  const gateReached = gateUsd !== null && spent >= gateUsd;

  const attempts = trace?.attempts ?? [];
  const startTimes = attempts
    .map((a) => parseUtcMs(a.started_at))
    .filter((v): v is number => v !== null);
  const endTimes = attempts
    .map((a) => parseUtcMs(a.finished_at))
    .filter((v): v is number => v !== null);

  const minStart = startTimes.length > 0 ? Math.min(...startTimes) : 0;
  const maxEnd =
    endTimes.length > 0
      ? Math.max(...endTimes)
      : minStart + Math.max(trace?.duration_ms ?? 1, 1);
  const totalSpanMs = Math.max(maxEnd - minStart, 1);
  const criticalSet = new Set(trace?.critical_path ?? []);

  return (
    <div className="h-full space-y-4 overflow-y-auto pr-1">
      {/* 顶部关键指标卡 */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span className="inline-flex items-center gap-1.5">
              <Coins className="h-4 w-4 text-emerald-400" />
              成本与 90% 预算闸门
            </span>
            <span className="font-mono text-[11px] text-slate-500">
              {cost?.model || "—"}
            </span>
          </div>
          <div className="mt-2 flex items-baseline justify-between">
            <span className="font-mono text-lg font-semibold text-slate-100">
              {formatUsd(spent)}
            </span>
            <span className="font-mono text-xs text-slate-400">
              {budget !== null ? `上限 ${formatUsd(budget)}` : "无预算上限"}
            </span>
          </div>
          {(cost?.planner_cost_usd !== undefined ||
            cost?.execution_cost_usd !== undefined ||
            cost?.compaction_cost_usd !== undefined) && (
            <div className="mt-1 flex flex-wrap items-center justify-between gap-1 font-mono text-[10px] text-slate-400">
              <span>规划 {formatUsd(cost?.planner_cost_usd ?? 0)}</span>
              <span>执行 {formatUsd(cost?.execution_cost_usd ?? 0)}</span>
              {(cost?.compaction_cost_usd ?? 0) > 0 && (
                <span>压缩 {formatUsd(cost?.compaction_cost_usd ?? 0)}</span>
              )}
            </div>
          )}
          {budget !== null && (
            <div className="mt-2.5">
              <div className="relative h-2 overflow-hidden rounded-full bg-slate-800">
                <div
                  className={`h-full rounded-full transition-[width] ${
                    gateReached
                      ? "bg-rose-500"
                      : pct >= 70
                        ? "bg-amber-400"
                        : "bg-emerald-500"
                  }`}
                  style={{ width: `${pct}%` }}
                />
                {/* 90% 闸门刻度线 */}
                <div
                  title={`90% 预算闸门 (${formatUsd(gateUsd)})`}
                  className="absolute bottom-0 top-0 w-0.5 bg-amber-300"
                  style={{ left: "90%" }}
                />
              </div>
              <div className="mt-1 flex justify-between font-mono text-[10px] text-slate-500">
                <span>已用 {pct.toFixed(1)}%</span>
                <span className={gateReached ? "text-rose-300" : "text-amber-300/90"}>
                  闸门 90% ({formatUsd(gateUsd)})
                </span>
              </div>
            </div>
          )}
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-4">
          <div className="flex items-center gap-1.5 text-xs text-slate-400">
            <Flame className="h-4 w-4 text-amber-400" />
            关键路径（Critical Path）
          </div>
          <div className="mt-2 font-mono text-lg font-semibold text-amber-200">
            {formatMs(trace?.critical_path_ms)}
          </div>
          <div className="mt-1.5 flex flex-wrap items-center gap-1 font-mono text-[11px] text-slate-300">
            {trace && trace.critical_path.length > 0 ? (
              trace.critical_path.map((nodeId, idx) => (
                <span key={nodeId} className="inline-flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => onSelectNode(nodeId)}
                    className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-200 hover:bg-amber-500/25"
                  >
                    {nodeId}
                  </button>
                  {idx + 1 < trace.critical_path.length && (
                    <span className="text-slate-600">→</span>
                  )}
                </span>
              ))
            ) : (
              <span className="text-slate-500">尚无耗时数据</span>
            )}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/75 p-4">
          <div className="flex items-center gap-1.5 text-xs text-slate-400">
            <Gauge className="h-4 w-4 text-indigo-400" />
            Token 与热点诊断
          </div>
          <div className="mt-2 font-mono text-lg font-semibold text-slate-100">
            {formatTokens((cost?.input_tokens ?? 0) + (cost?.output_tokens ?? 0))} tok
          </div>
          <div className="mt-1.5 space-y-0.5 font-mono text-[11px] text-slate-400">
            <div>
              In {formatTokens(cost?.input_tokens)} / Out {formatTokens(cost?.output_tokens)}
            </div>
            {(cost?.cached_input_tokens ?? trace?.cache?.cached_input_tokens ?? 0) > 0 && (
              <div className="text-emerald-300/90">
                KV-Cache 命中{" "}
                {(((cost?.cache_hit_rate ?? trace?.cache?.cache_hit_rate ?? 0) * 100)).toFixed(1)}%
                （省 {formatUsd(cost?.cache_saved_usd ?? trace?.cache?.cache_saved_usd ?? 0)}）
              </div>
            )}
            {trace?.slowest_node && (
              <div className="truncate">
                最慢节点：<span className="text-slate-200">{trace.slowest_node.node_id}</span> (
                {formatMs(trace.slowest_node.duration_ms)})
              </div>
            )}
          </div>
        </div>
      </div>

      {/* 多模型分摊成本明细（Phase 1/5 O/ + A/ 混合路由） */}
      {cost?.by_model && Object.keys(cost.by_model).length > 0 && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-2.5 text-xs font-semibold text-slate-200">
            多模型成本分摊（by_model）
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left font-mono text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-[11px] text-slate-500">
                  <th className="pb-2 pr-3 font-medium">模型</th>
                  <th className="pb-2 pr-3 font-medium">Input / Output</th>
                  <th className="pb-2 pr-3 font-medium">Cache 命中</th>
                  <th className="pb-2 text-right font-medium">费用 (USD)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70 text-slate-300">
                {Object.entries(cost.by_model).map(([modelName, stats]) => (
                  <tr key={modelName}>
                    <td className="py-2 pr-3 text-indigo-300">{modelName}</td>
                    <td className="num-tabular py-2 pr-3">
                      {formatTokens(stats.input_tokens)} / {formatTokens(stats.output_tokens)}
                    </td>
                    <td className="num-tabular py-2 pr-3 text-emerald-300">
                      {formatTokens(stats.cached_input_tokens)}
                    </td>
                    <td className="num-tabular py-2 text-right text-slate-100">
                      {formatUsd(stats.cost_usd)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* 瀑布流时间线 */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
            <Activity className="h-4 w-4 text-indigo-400" />
            节点执行瀑布流（总墙钟 {formatMs(trace?.duration_ms)}）
          </div>
          <div className="flex items-center gap-3 text-[11px] text-slate-400">
            <span className="inline-flex items-center gap-1.5">
              <span className="h-2.5 w-2.5 rounded-sm bg-indigo-500" />
              LLM 延迟 (llm_ms)
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="h-2.5 w-2.5 rounded-sm bg-cyan-500/45" />
              工具/排队开销
            </span>
          </div>
        </div>

        {trace?.planner &&
          (trace.planner.input_tokens > 0 ||
            trace.planner.output_tokens > 0 ||
            trace.planner.duration_ms > 0) && (
            <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-sky-500/30 bg-sky-950/20 px-3 py-2 text-xs">
              <div className="flex items-center gap-2">
                <span className="rounded bg-sky-500/20 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-sky-300">
                  PLANNER
                </span>
                <span className="text-slate-300">DAG 规划阶段（不占用节点重试）</span>
              </div>
              <div className="flex items-center gap-3 font-mono text-[11px] text-slate-300">
                <span>耗时 {formatMs(trace.planner.duration_ms)}</span>
                <span>
                  {formatTokens(trace.planner.input_tokens + trace.planner.output_tokens)} tok ·{" "}
                  <span className="text-sky-300">{formatUsd(trace.planner.cost_usd)}</span>
                </span>
              </div>
            </div>
          )}

        {attempts.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-800 p-6 text-center text-xs text-slate-500">
            暂无节点执行记录。
          </div>
        ) : (
          <div className="space-y-2.5">
            {attempts.map((att) => {
              const sMs = parseUtcMs(att.started_at);
              const wallMs = att.duration_ms ?? 0;
              const leftPct =
                sMs !== null ? Math.max(0, Math.min(96, ((sMs - minStart) / totalSpanMs) * 100)) : 0;
              const widthPct = Math.max(
                2,
                Math.min(100 - leftPct, (wallMs / totalSpanMs) * 100)
              );
              const llmRatio = wallMs > 0 ? Math.min(100, (att.llm_ms / wallMs) * 100) : 0;
              const isCrit = criticalSet.has(att.node_id);

              return (
                <button
                  key={att.task_id}
                  type="button"
                  onClick={() => onSelectNode(att.node_id)}
                  className="group block w-full rounded-lg border border-slate-800/80 bg-slate-950/60 p-2.5 text-left transition hover:border-slate-700"
                >
                  <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex items-center gap-2">
                      <span className="font-mono font-semibold text-slate-100">
                        {att.node_id}
                      </span>
                      <span className="font-mono text-[10px] text-slate-500">
                        #{att.attempt}
                      </span>
                      <StatusBadge status={att.status} compact />
                      {isCrit && (
                        <span className="inline-flex items-center gap-0.5 rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">
                          <Zap className="h-2.5 w-2.5" />
                          关键路径
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-3 font-mono text-[11px] text-slate-400">
                      <span>墙钟 {formatMs(att.duration_ms)}</span>
                      <span className="text-indigo-300">LLM {formatMs(att.llm_ms)}</span>
                      <span>
                        {formatTokens(att.input_tokens + att.output_tokens)} tok ·{" "}
                        {formatUsd(att.cost_usd)}
                      </span>
                    </div>
                  </div>

                  <div className="relative h-3.5 w-full overflow-hidden rounded bg-slate-900">
                    <div
                      className="absolute bottom-0 top-0 overflow-hidden rounded bg-cyan-500/40"
                      style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                    >
                      <div
                        className={`h-full ${isCrit ? "bg-amber-500/85" : "bg-indigo-500/90"}`}
                        style={{ width: `${llmRatio}%` }}
                      />
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
