import type { AgentRole, TaskStatus, WorkflowStatus } from "../types/api";

type AnyStatus = WorkflowStatus | TaskStatus | "UNSCHEDULED" | string;

const STATUS_STYLES: Record<string, { bg: string; text: string; dot: string; label: string }> = {
  PLANNING: {
    bg: "bg-sky-500/15 border-sky-500/30",
    text: "text-sky-300",
    dot: "bg-sky-400 animate-pulse",
    label: "PLANNING",
  },
  PENDING: {
    bg: "bg-slate-500/15 border-slate-500/30",
    text: "text-slate-300",
    dot: "bg-slate-400",
    label: "PENDING",
  },
  UNSCHEDULED: {
    bg: "bg-slate-800/70 border-slate-700/60",
    text: "text-slate-400",
    dot: "bg-slate-500",
    label: "QUEUED",
  },
  RUNNING: {
    bg: "bg-indigo-500/15 border-indigo-400/40",
    text: "text-indigo-200",
    dot: "bg-indigo-400 animate-pulse",
    label: "RUNNING",
  },
  WAITING_APPROVAL: {
    bg: "bg-amber-500/15 border-amber-400/45",
    text: "text-amber-200",
    dot: "bg-amber-400 animate-pulse",
    label: "APPROVAL",
  },
  COMPLETED: {
    bg: "bg-emerald-500/15 border-emerald-500/35",
    text: "text-emerald-300",
    dot: "bg-emerald-400",
    label: "COMPLETED",
  },
  FAILED: {
    bg: "bg-rose-500/15 border-rose-500/40",
    text: "text-rose-300",
    dot: "bg-rose-400",
    label: "FAILED",
  },
  BUDGET_EXCEEDED: {
    bg: "bg-orange-500/20 border-orange-400/50",
    text: "text-orange-200",
    dot: "bg-orange-400",
    label: "BUDGET_EXCEEDED",
  },
  CANCELLED: {
    bg: "bg-zinc-600/20 border-zinc-500/40",
    text: "text-zinc-300",
    dot: "bg-zinc-400",
    label: "CANCELLED",
  },
};

export function StatusBadge({ status, compact = false }: { status: AnyStatus; compact?: boolean }) {
  const style = STATUS_STYLES[status] ?? STATUS_STYLES.PENDING;
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border font-mono uppercase tracking-wide ${
        compact ? "px-2 py-0.5 text-[10px]" : "px-2.5 py-0.5 text-[11px]"
      } ${style.bg} ${style.text}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${style.dot}`} />
      {style.label}
    </span>
  );
}

const ROLE_STYLES: Record<string, string> = {
  researcher: "bg-cyan-500/15 text-cyan-300 border-cyan-500/30",
  analyst: "bg-violet-500/15 text-violet-300 border-violet-500/30",
  writer: "bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/30",
  market_intel: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  media_strategist: "bg-teal-500/15 text-teal-300 border-teal-500/30",
  creative_director: "bg-indigo-500/15 text-indigo-200 border-indigo-500/35",
  ad_compliance_auditor: "bg-rose-500/15 text-rose-300 border-rose-500/35",
  campaign_publisher: "bg-amber-500/15 text-amber-200 border-amber-500/35",
};

export function RoleBadge({ role }: { role?: AgentRole }) {
  const key = role ?? "researcher";
  const cls = ROLE_STYLES[key] ?? "bg-slate-700/50 text-slate-300 border-slate-600/50";
  return (
    <span className={`inline-flex items-center rounded border px-1.5 py-0.5 font-mono text-[10px] ${cls}`}>
      {key}
    </span>
  );
}

export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
}

export function formatUsd(usd: number | null | undefined): string {
  if (usd === null || usd === undefined) return "—";
  if (usd === 0) return "$0.0000";
  if (usd < 0.01) return `$${usd.toFixed(6)}`;
  return `$${usd.toFixed(4)}`;
}

export function formatTokens(n: number | null | undefined): string {
  if (n === null || n === undefined) return "0";
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}
