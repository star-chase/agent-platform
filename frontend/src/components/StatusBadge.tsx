import {
  BarChart3,
  Globe2,
  PenTool,
  Rocket,
  Search,
  ShieldCheck,
  Sparkles,
  TrendingUp,
} from "lucide-react";
import type { ComponentType } from "react";
import type { AgentRole, TaskStatus, WorkflowStatus } from "../types/api";

type AnyStatus = WorkflowStatus | TaskStatus | "UNSCHEDULED" | string;

interface StatusMeta {
  bg: string;
  border: string;
  text: string;
  dot: string;
  pulse?: boolean;
  label: string;
}

const STATUS_META: Record<string, StatusMeta> = {
  PLANNING: {
    bg: "var(--info-soft)",
    border: "var(--info-border)",
    text: "var(--info-text)",
    dot: "var(--info)",
    pulse: true,
    label: "规划中",
  },
  PENDING: {
    bg: "var(--bg-elevated)",
    border: "var(--border-default)",
    text: "var(--text-secondary)",
    dot: "var(--text-muted)",
    label: "待派发",
  },
  UNSCHEDULED: {
    bg: "transparent",
    border: "var(--border-subtle)",
    text: "var(--text-muted)",
    dot: "var(--text-faint)",
    label: "排队中",
  },
  RUNNING: {
    bg: "var(--info-soft)",
    border: "var(--info-border)",
    text: "var(--info-text)",
    dot: "var(--info)",
    pulse: true,
    label: "执行中",
  },
  WAITING_APPROVAL: {
    bg: "var(--warn-soft)",
    border: "var(--warn-border)",
    text: "var(--warn-text)",
    dot: "var(--warn)",
    pulse: true,
    label: "待审批",
  },
  COMPLETED: {
    bg: "var(--success-soft)",
    border: "var(--success-border)",
    text: "var(--success-text)",
    dot: "var(--success)",
    label: "已完成",
  },
  FAILED: {
    bg: "var(--danger-soft)",
    border: "var(--danger-border)",
    text: "var(--danger-text)",
    dot: "var(--danger)",
    label: "已失败",
  },
  BUDGET_EXCEEDED: {
    bg: "var(--warn-soft)",
    border: "var(--danger-border)",
    text: "var(--danger-text)",
    dot: "var(--danger)",
    label: "预算超限",
  },
  CANCELLED: {
    bg: "var(--bg-elevated)",
    border: "var(--border-subtle)",
    text: "var(--text-muted)",
    dot: "var(--text-faint)",
    label: "已取消",
  },
};

export function statusColorVar(status: AnyStatus): string {
  return (STATUS_META[status] ?? STATUS_META.PENDING).dot;
}

export function StatusBadge({
  status,
  compact = false,
}: {
  status: AnyStatus;
  compact?: boolean;
}) {
  const meta = STATUS_META[status] ?? STATUS_META.PENDING;
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border font-medium leading-none tracking-wide ${
        compact ? "px-2 py-[3px] text-[10px]" : "px-2.5 py-1 text-[11px]"
      }`}
      style={{
        backgroundColor: meta.bg,
        borderColor: meta.border,
        color: meta.text,
      }}
      title={status}
    >
      <span
        className={`h-1.5 w-1.5 rounded-full ${meta.pulse ? "animate-pulse-soft" : ""}`}
        style={{ backgroundColor: meta.dot }}
      />
      {meta.label}
    </span>
  );
}

interface RoleMeta {
  label: string;
  bg: string;
  border: string;
  text: string;
  icon: ComponentType<{ className?: string }>;
}

export const ROLE_META: Record<string, RoleMeta> = {
  market_intel: {
    label: "竞品情报",
    bg: "var(--info-soft)",
    border: "var(--info-border)",
    text: "var(--info-text)",
    icon: Globe2,
  },
  media_strategist: {
    label: "媒介预算",
    bg: "var(--accent-soft)",
    border: "var(--accent-border)",
    text: "var(--accent-text)",
    icon: TrendingUp,
  },
  creative_director: {
    label: "创意总监",
    bg: "var(--success-soft)",
    border: "var(--success-border)",
    text: "var(--success-text)",
    icon: Sparkles,
  },
  ad_compliance_auditor: {
    label: "合规审校",
    bg: "var(--danger-soft)",
    border: "var(--danger-border)",
    text: "var(--danger-text)",
    icon: ShieldCheck,
  },
  campaign_publisher: {
    label: "投放发布",
    bg: "var(--warn-soft)",
    border: "var(--warn-border)",
    text: "var(--warn-text)",
    icon: Rocket,
  },
  researcher: {
    label: "调研员",
    bg: "var(--info-soft)",
    border: "var(--info-border)",
    text: "var(--info-text)",
    icon: Search,
  },
  analyst: {
    label: "分析师",
    bg: "var(--accent-soft)",
    border: "var(--accent-border)",
    text: "var(--accent-text)",
    icon: BarChart3,
  },
  writer: {
    label: "撰稿人",
    bg: "var(--warn-soft)",
    border: "var(--warn-border)",
    text: "var(--warn-text)",
    icon: PenTool,
  },
};

export function getRoleMeta(role?: AgentRole): RoleMeta {
  return (
    ROLE_META[role ?? "researcher"] ?? {
      label: role ?? "agent",
      bg: "var(--bg-elevated)",
      border: "var(--border-default)",
      text: "var(--text-secondary)",
      icon: Sparkles,
    }
  );
}

export function RoleBadge({
  role,
  showIcon = true,
  codeOnly = false,
}: {
  role?: AgentRole;
  showIcon?: boolean;
  codeOnly?: boolean;
}) {
  const key = role ?? "researcher";
  const meta = getRoleMeta(key);
  const Icon = meta.icon;
  return (
    <span
      className="inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[10px] font-medium"
      style={{
        backgroundColor: meta.bg,
        borderColor: meta.border,
        color: meta.text,
      }}
      title={key}
    >
      {showIcon && <Icon className="h-2.5 w-2.5 shrink-0" />}
      <span className={codeOnly ? "font-mono" : ""}>{codeOnly ? key : meta.label}</span>
    </span>
  );
}

/** Clean circular SVG compliance score gauge */
export function ScoreRing({
  score,
  size = 56,
  strokeWidth = 5,
}: {
  score: number;
  size?: number;
  strokeWidth?: number;
}) {
  const clamped = Math.max(0, Math.min(100, Math.round(score)));
  const r = (size - strokeWidth) / 2;
  const circ = 2 * Math.PI * r;
  const offset = circ * (1 - clamped / 100);
  const color =
    clamped >= 90 ? "var(--success)" : clamped >= 65 ? "var(--warn)" : "var(--danger)";

  return (
    <div
      className="relative inline-flex shrink-0 items-center justify-center"
      style={{ width: size, height: size }}
      aria-label={`合规分 ${clamped}`}
    >
      <svg width={size} height={size} className="-rotate-90">
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          stroke="var(--border-default)"
          strokeWidth={strokeWidth}
        />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          stroke={color}
          strokeWidth={strokeWidth}
          strokeLinecap="round"
          strokeDasharray={circ}
          strokeDashoffset={offset}
          style={{ transition: "stroke-dashoffset 450ms cubic-bezier(0.22, 1, 0.36, 1)" }}
        />
      </svg>
      <span
        className="num-tabular absolute font-mono text-sm font-semibold"
        style={{ color: "var(--text-primary)" }}
      >
        {clamped}
      </span>
    </div>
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

export function formatChannelLabel(ch?: string): string {
  if (ch === "xiaohongshu") return "小红书";
  if (ch === "douyin") return "抖音";
  if (ch === "wechat") return "微信视频号";
  return ch || "通用渠道";
}

export function channelBadgeStyle(ch?: string) {
  if (ch === "xiaohongshu") {
    return { backgroundColor: "var(--xhs-bg)", color: "var(--xhs-text)", borderColor: "var(--xhs-border)" };
  }
  if (ch === "douyin") {
    return { backgroundColor: "var(--dy-bg)", color: "var(--dy-text)", borderColor: "var(--dy-border)" };
  }
  if (ch === "wechat") {
    return { backgroundColor: "var(--wx-bg)", color: "var(--wx-text)", borderColor: "var(--wx-border)" };
  }
  return {
    backgroundColor: "var(--bg-elevated)",
    color: "var(--text-secondary)",
    borderColor: "var(--border-default)",
  };
}
