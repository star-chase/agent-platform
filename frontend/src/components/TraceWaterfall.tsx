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

  const plannerUsd = cost?.planner_cost_usd ?? 0;
  const execUsd = cost?.execution_cost_usd ?? 0;
  const compactUsd = cost?.compaction_cost_usd ?? 0;
  const phaseTotal = Math.max(plannerUsd + execUsd + compactUsd, 0.000001);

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

  const cacheHitRate = (cost?.cache_hit_rate ?? trace?.cache?.cache_hit_rate ?? 0) * 100;
  const cacheSaved = cost?.cache_saved_usd ?? trace?.cache?.cache_saved_usd ?? 0;
  const hasCache = (cost?.cached_input_tokens ?? trace?.cache?.cached_input_tokens ?? 0) > 0;

  const modelEntries = cost?.by_model ? Object.entries(cost.by_model) : [];
  const maxModelCost = Math.max(...modelEntries.map(([, s]) => s.cost_usd), 0.000001);

  return (
    <div className="h-full space-y-4 overflow-y-auto pr-1">
      {/* KPI Strip */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        {/* Cost & 90% gate */}
        <div className="surface-card rounded-2xl p-4">
          <div className="flex items-center justify-between text-xs" style={{ color: "var(--text-muted)" }}>
            <span className="inline-flex items-center gap-1.5 font-medium">
              <Coins className="h-3.5 w-3.5" style={{ color: "var(--success)" }} />
              成本与 90% 闸门
            </span>
            <span className="truncate font-mono text-[10px]">{cost?.model || "—"}</span>
          </div>
          <div className="mt-2.5 flex items-baseline justify-between gap-2">
            <span
              className="num-tabular font-mono text-2xl font-semibold tracking-tight"
              style={{ color: "var(--text-primary)" }}
            >
              {formatUsd(spent)}
            </span>
            <span className="num-tabular font-mono text-[11px]" style={{ color: "var(--text-muted)" }}>
              {budget !== null ? `/ ${formatUsd(budget)}` : "无上限"}
            </span>
          </div>

          {budget !== null && (
            <div className="mt-3">
              <div
                className="relative h-2 overflow-hidden rounded-full"
                style={{ backgroundColor: "var(--bg-inset)" }}
              >
                <div
                  className="h-full rounded-full transition-[width] duration-300"
                  style={{
                    width: `${pct}%`,
                    backgroundColor: gateReached
                      ? "var(--danger)"
                      : pct >= 70
                        ? "var(--warn)"
                        : "var(--accent)",
                  }}
                />
                <div
                  title={`90% 预算闸门 (${formatUsd(gateUsd)})`}
                  className="absolute bottom-0 top-0 w-0.5"
                  style={{ left: "90%", backgroundColor: "var(--warn)" }}
                />
              </div>
              <div className="num-tabular mt-1.5 flex justify-between font-mono text-[10px]">
                <span style={{ color: "var(--text-muted)" }}>已用 {pct.toFixed(1)}%</span>
                <span style={{ color: gateReached ? "var(--danger-text)" : "var(--warn-text)" }}>
                  闸门 {formatUsd(gateUsd)}
                </span>
              </div>
            </div>
          )}

          {/* Stacked cost breakdown */}
          {plannerUsd + execUsd + compactUsd > 0 && (
            <div className="mt-3 space-y-1.5">
              <div
                className="flex h-1.5 w-full overflow-hidden rounded-full"
                style={{ backgroundColor: "var(--bg-inset)" }}
              >
                <div
                  style={{ width: `${(plannerUsd / phaseTotal) * 100}%`, backgroundColor: "var(--info)" }}
                  title={`规划 ${formatUsd(plannerUsd)}`}
                />
                <div
                  style={{ width: `${(execUsd / phaseTotal) * 100}%`, backgroundColor: "var(--accent)" }}
                  title={`执行 ${formatUsd(execUsd)}`}
                />
                <div
                  style={{ width: `${(compactUsd / phaseTotal) * 100}%`, backgroundColor: "var(--warn)" }}
                  title={`压缩 ${formatUsd(compactUsd)}`}
                />
              </div>
              <div className="num-tabular flex flex-wrap gap-x-3 gap-y-0.5 font-mono text-[10px]" style={{ color: "var(--text-muted)" }}>
                <span>规划 {formatUsd(plannerUsd)}</span>
                <span>执行 {formatUsd(execUsd)}</span>
                {compactUsd > 0 && <span>压缩 {formatUsd(compactUsd)}</span>}
              </div>
            </div>
          )}
        </div>

        {/* Critical Path */}
        <div className="surface-card rounded-2xl p-4">
          <div className="flex items-center gap-1.5 text-xs font-medium" style={{ color: "var(--text-muted)" }}>
            <Flame className="h-3.5 w-3.5" style={{ color: "var(--warn)" }} />
            关键路径延迟
          </div>
          <div
            className="num-tabular mt-2.5 font-mono text-2xl font-semibold tracking-tight"
            style={{ color: "var(--warn-text)" }}
          >
            {formatMs(trace?.critical_path_ms)}
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-1 font-mono text-[11px]">
            {trace && trace.critical_path.length > 0 ? (
              trace.critical_path.map((nodeId, idx) => (
                <span key={nodeId} className="inline-flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => onSelectNode(nodeId)}
                    className="rounded-md border px-1.5 py-0.5 font-medium transition-opacity hover:opacity-80"
                    style={{
                      backgroundColor: "var(--warn-soft)",
                      borderColor: "var(--warn-border)",
                      color: "var(--warn-text)",
                    }}
                  >
                    {nodeId}
                  </button>
                  {idx + 1 < trace.critical_path.length && (
                    <span style={{ color: "var(--text-faint)" }}>→</span>
                  )}
                </span>
              ))
            ) : (
              <span style={{ color: "var(--text-muted)" }}>尚无耗时数据</span>
            )}
          </div>
        </div>

        {/* Tokens & KV-Cache */}
        <div className="surface-card rounded-2xl p-4">
          <div className="flex items-center gap-1.5 text-xs font-medium" style={{ color: "var(--text-muted)" }}>
            <Gauge className="h-3.5 w-3.5" style={{ color: "var(--info)" }} />
            Token 与热点诊断
          </div>
          <div
            className="num-tabular mt-2.5 font-mono text-2xl font-semibold tracking-tight"
            style={{ color: "var(--text-primary)" }}
          >
            {formatTokens((cost?.input_tokens ?? 0) + (cost?.output_tokens ?? 0))}
            <span className="ml-1 text-xs font-normal" style={{ color: "var(--text-muted)" }}>
              tokens
            </span>
          </div>
          <div className="num-tabular mt-2.5 space-y-1 font-mono text-[11px]" style={{ color: "var(--text-secondary)" }}>
            <div>
              In {formatTokens(cost?.input_tokens)} · Out {formatTokens(cost?.output_tokens)}
            </div>
            {hasCache && (
              <div style={{ color: "var(--success-text)" }}>
                KV-Cache 命中 {cacheHitRate.toFixed(1)}% · 省 {formatUsd(cacheSaved)}
              </div>
            )}
            {trace?.slowest_node && (
              <div className="truncate" style={{ color: "var(--text-muted)" }}>
                最慢：
                <button
                  type="button"
                  onClick={() => onSelectNode(trace.slowest_node!.node_id)}
                  className="underline decoration-dotted underline-offset-2"
                  style={{ color: "var(--text-primary)" }}
                >
                  {trace.slowest_node.node_id}
                </button>{" "}
                ({formatMs(trace.slowest_node.duration_ms)})
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Multi-model cost breakdown */}
      {modelEntries.length > 0 && (
        <div className="surface-card rounded-2xl p-4">
          <div className="mb-3 text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
            多模型成本分摊
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left font-mono text-xs">
              <thead>
                <tr
                  className="border-b text-[10px] uppercase tracking-wider"
                  style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
                >
                  <th className="pb-2 pr-3 font-medium">模型</th>
                  <th className="pb-2 pr-3 font-medium">Input / Output</th>
                  <th className="pb-2 pr-3 font-medium">Cache 命中</th>
                  <th className="pb-2 pr-3 font-medium">费用占比</th>
                  <th className="pb-2 text-right font-medium">费用 (USD)</th>
                </tr>
              </thead>
              <tbody className="divider-list">
                {modelEntries.map(([modelName, stats]) => (
                  <tr key={modelName}>
                    <td className="py-2.5 pr-3 font-medium" style={{ color: "var(--accent-text)" }}>
                      {modelName}
                    </td>
                    <td className="num-tabular py-2.5 pr-3" style={{ color: "var(--text-secondary)" }}>
                      {formatTokens(stats.input_tokens)} / {formatTokens(stats.output_tokens)}
                    </td>
                    <td className="num-tabular py-2.5 pr-3" style={{ color: "var(--success-text)" }}>
                      {formatTokens(stats.cached_input_tokens)}
                    </td>
                    <td className="py-2.5 pr-3">
                      <div
                        className="h-1.5 w-28 overflow-hidden rounded-full"
                        style={{ backgroundColor: "var(--bg-inset)" }}
                      >
                        <div
                          className="h-full rounded-full"
                          style={{
                            width: `${Math.max(4, (stats.cost_usd / maxModelCost) * 100)}%`,
                            backgroundColor: "var(--accent)",
                          }}
                        />
                      </div>
                    </td>
                    <td
                      className="num-tabular py-2.5 text-right font-semibold"
                      style={{ color: "var(--text-primary)" }}
                    >
                      {formatUsd(stats.cost_usd)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Waterfall timeline with ruler */}
      <div className="surface-card rounded-2xl p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
            <Activity className="h-4 w-4" style={{ color: "var(--accent-text)" }} />
            节点执行时间轴
            <span className="num-tabular font-mono font-normal" style={{ color: "var(--text-muted)" }}>
              ({formatMs(trace?.duration_ms)})
            </span>
          </div>
          <div className="flex items-center gap-3 text-[11px]" style={{ color: "var(--text-muted)" }}>
            <span className="inline-flex items-center gap-1.5">
              <span className="h-2.5 w-2.5 rounded-sm" style={{ backgroundColor: "var(--info)" }} />
              LLM 延迟
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="h-2.5 w-2.5 rounded-sm" style={{ backgroundColor: "var(--warn)" }} />
              关键路径 LLM
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="h-2.5 w-2.5 rounded-sm" style={{ backgroundColor: "var(--accent-border)" }} />
              工具 / 排队
            </span>
          </div>
        </div>

        {trace?.planner &&
          (trace.planner.input_tokens > 0 ||
            trace.planner.output_tokens > 0 ||
            trace.planner.duration_ms > 0) && (
            <div
              className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3.5 py-2.5 text-xs"
              style={{
                backgroundColor: "var(--info-soft)",
                borderColor: "var(--info-border)",
              }}
            >
              <div className="flex items-center gap-2">
                <span
                  className="rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold"
                  style={{ backgroundColor: "var(--bg-surface)", color: "var(--info-text)" }}
                >
                  PLANNER
                </span>
                <span style={{ color: "var(--text-secondary)" }}>DAG 规划阶段</span>
              </div>
              <div className="num-tabular flex items-center gap-3 font-mono text-[11px]" style={{ color: "var(--text-secondary)" }}>
                <span>耗时 {formatMs(trace.planner.duration_ms)}</span>
                <span>
                  {formatTokens(trace.planner.input_tokens + trace.planner.output_tokens)} tok ·{" "}
                  <span style={{ color: "var(--info-text)" }}>
                    {formatUsd(trace.planner.cost_usd)}
                  </span>
                </span>
              </div>
            </div>
          )}

        {attempts.length === 0 ? (
          <div
            className="rounded-xl border border-dashed p-8 text-center text-xs"
            style={{ borderColor: "var(--border-default)", color: "var(--text-muted)" }}
          >
            暂无节点执行记录。
          </div>
        ) : (
          <div className="space-y-2">
            {/* Ruler ticks */}
            <div
              className="num-tabular flex justify-between px-3 font-mono text-[10px]"
              style={{ color: "var(--text-faint)" }}
            >
              {[0, 0.25, 0.5, 0.75, 1].map((ratio) => (
                <span key={ratio}>{formatMs(totalSpanMs * ratio)}</span>
              ))}
            </div>

            {attempts.map((att) => {
              const sMs = parseUtcMs(att.started_at);
              const wallMs = att.duration_ms ?? 0;
              const leftPct =
                sMs !== null ? Math.max(0, Math.min(96, ((sMs - minStart) / totalSpanMs) * 100)) : 0;
              const widthPct = Math.max(2, Math.min(100 - leftPct, (wallMs / totalSpanMs) * 100));
              const llmRatio = wallMs > 0 ? Math.min(100, (att.llm_ms / wallMs) * 100) : 0;
              const isCrit = criticalSet.has(att.node_id);

              return (
                <button
                  key={att.task_id}
                  type="button"
                  onClick={() => onSelectNode(att.node_id)}
                  className="surface-inset group block w-full rounded-xl p-3 text-left transition-all hover:border-[var(--border-strong)]"
                  title={`点击查看 ${att.node_id} 执行轨迹（墙钟 ${formatMs(att.duration_ms)} / LLM ${formatMs(att.llm_ms)}）`}
                >
                  <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex items-center gap-2">
                      <span
                        className="font-mono font-semibold"
                        style={{ color: "var(--text-primary)" }}
                      >
                        {att.node_id}
                      </span>
                      <span className="num-tabular font-mono text-[10px]" style={{ color: "var(--text-muted)" }}>
                        #{att.attempt}
                      </span>
                      <StatusBadge status={att.status} compact />
                      {isCrit && (
                        <span
                          className="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-[10px] font-medium"
                          style={{ backgroundColor: "var(--warn-soft)", color: "var(--warn-text)" }}
                        >
                          <Zap className="h-2.5 w-2.5" />
                          关键路径
                        </span>
                      )}
                    </div>
                    <div className="num-tabular flex items-center gap-3 font-mono text-[11px]" style={{ color: "var(--text-muted)" }}>
                      <span>墙钟 {formatMs(att.duration_ms)}</span>
                      <span style={{ color: "var(--info-text)" }}>LLM {formatMs(att.llm_ms)}</span>
                      <span>
                        {formatTokens(att.input_tokens + att.output_tokens)} tok · {formatUsd(att.cost_usd)}
                      </span>
                    </div>
                  </div>

                  {/* Track with vertical quarter guide lines */}
                  <div
                    className="relative h-3 w-full overflow-hidden rounded-full"
                    style={{ backgroundColor: "var(--bg-elevated)" }}
                  >
                    {[25, 50, 75].map((pos) => (
                      <div
                        key={pos}
                        className="pointer-events-none absolute bottom-0 top-0 w-px"
                        style={{ left: `${pos}%`, backgroundColor: "var(--border-subtle)" }}
                      />
                    ))}
                    <div
                      className="absolute bottom-0 top-0 overflow-hidden rounded-full transition-all group-hover:brightness-110"
                      style={{
                        left: `${leftPct}%`,
                        width: `${widthPct}%`,
                        backgroundColor: "var(--accent-border)",
                      }}
                    >
                      <div
                        className="h-full"
                        style={{
                          width: `${llmRatio}%`,
                          backgroundColor: isCrit ? "var(--warn)" : "var(--info)",
                        }}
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
