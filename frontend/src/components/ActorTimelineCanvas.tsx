import { useEffect, useMemo, useState } from "react";
import {
  Background,
  Controls,
  MarkerType,
  ReactFlow,
  type Edge,
  type Node,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  Lock,
  Pause,
  Play,
  RotateCcw,
  ShieldAlert,
  SkipForward,
  Swords,
} from "lucide-react";
import type { ActorEventRecord, ActorGraphSnapshot, ActorNodeRecord } from "../types/api";

interface Props {
  snapshot: ActorGraphSnapshot | null;
  loading?: boolean;
}

const EDGE_COLORS: Record<string, { color: string; label: string; dashed?: boolean }> = {
  fork: { color: "#8b5cf6", label: "Fork 派生" },
  spawn: { color: "#06b6d4", label: "Spawn 拉起" },
  send: { color: "#f59e0b", label: "Send 信箱" },
  veto: { color: "#ef4444", label: "RedTeam 质询", dashed: true },
  splice: { color: "#10b981", label: "Splice 改图" },
  cancel: { color: "#fb7185", label: "Cancel 淘汰", dashed: true },
  depends_on: { color: "#64748b", label: "依赖" },
};

const EVENT_LABELS: Record<string, string> = {
  node_spawned: "拉起节点",
  node_forked: "并行 Fork",
  edge_spliced: "动态改图",
  message_sent: "红队/信箱消息",
  node_cancelled: "淘汰/早停",
  guardrail_blocked: "护栏硬拦截",
  generation_started: "开启新一代",
  pk_completed: "双向盲评 PK",
  evolution_proposed: "双轨进化提议",
};

function computeLayout(nodes: ActorNodeRecord[]): Map<string, { x: number; y: number }> {
  const pos = new Map<string, { x: number; y: number }>();
  const buckets = new Map<string, ActorNodeRecord[]>();
  for (const n of nodes) {
    const colKey = n.protected ? "gate" : `g${n.generation}-d${n.depth}`;
    const arr = buckets.get(colKey) ?? [];
    arr.push(n);
    buckets.set(colKey, arr);
  }
  const orderedKeys = Array.from(buckets.keys()).sort((a, b) => {
    if (a === "gate") return 1;
    if (b === "gate") return -1;
    return a.localeCompare(b);
  });
  orderedKeys.forEach((key, colIdx) => {
    const group = buckets.get(key) ?? [];
    group.forEach((node, rowIdx) => {
      pos.set(node.node_id, {
        x: colIdx * 245 + 30,
        y: rowIdx * 112 + 40,
      });
    });
  });
  return pos;
}

export function ActorTimelineCanvas({ snapshot, loading }: Props) {
  const maxSeq = snapshot?.events.length ?? 0;
  const [cursor, setCursor] = useState<number>(maxSeq);
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    setCursor(maxSeq);
    setPlaying(false);
  }, [snapshot?.workflow_id, maxSeq]);

  useEffect(() => {
    if (!playing) return;
    if (cursor >= maxSeq) {
      setPlaying(false);
      return;
    }
    const timer = window.setTimeout(() => {
      setCursor((c) => Math.min(maxSeq, c + 1));
    }, 380);
    return () => window.clearTimeout(timer);
  }, [playing, cursor, maxSeq]);

  const visibleEvents = useMemo<ActorEventRecord[]>(() => {
    if (!snapshot) return [];
    return snapshot.events.slice(0, cursor);
  }, [snapshot, cursor]);

  const { visibleNodeIds, cancelledNodeIds, blockedNodeIds } = useMemo(() => {
    const seen = new Set<string>();
    const cancelled = new Set<string>();
    const blocked = new Set<string>();
    if (!snapshot) return { visibleNodeIds: seen, cancelledNodeIds: cancelled, blockedNodeIds: blocked };
    if (cursor >= maxSeq) {
      snapshot.nodes.forEach((n) => {
        seen.add(n.node_id);
        if (n.status === "CANCELLED") cancelled.add(n.node_id);
      });
    } else {
      for (const ev of visibleEvents) {
        if (ev.actor_node_id && ev.actor_node_id !== "system") seen.add(ev.actor_node_id);
        if (ev.target_node_id) {
          if (ev.event_type === "node_spawned" || ev.event_type === "node_forked") {
            seen.add(ev.target_node_id);
          } else if (ev.event_type === "node_cancelled") {
            cancelled.add(ev.target_node_id);
          } else if (ev.event_type === "guardrail_blocked") {
            blocked.add(ev.target_node_id);
          }
        }
      }
      // 兜底保证至少显示 root
      if (snapshot.nodes[0]) seen.add(snapshot.nodes[0].node_id);
    }
    return { visibleNodeIds: seen, cancelledNodeIds: cancelled, blockedNodeIds: blocked };
  }, [snapshot, visibleEvents, cursor, maxSeq]);

  const { flowNodes, flowEdges } = useMemo(() => {
    if (!snapshot) return { flowNodes: [] as Node[], flowEdges: [] as Edge[] };
    const positions = computeLayout(snapshot.nodes);
    const activeNodes = snapshot.nodes.filter((n) => visibleNodeIds.has(n.node_id));

    const nodes: Node[] = activeNodes.map((n) => {
      const p = positions.get(n.node_id) ?? { x: 0, y: 0 };
      const isCancelled = cancelledNodeIds.has(n.node_id);
      const isBlockedTarget = blockedNodeIds.has(n.node_id);
      const outcome = typeof n.metadata?.outcome === "string" ? n.metadata.outcome : null;
      const rating =
        typeof n.metadata?.effective_rating === "number"
          ? n.metadata.effective_rating.toFixed(1)
          : null;

      const borderColor = n.protected
        ? isBlockedTarget
          ? "#ef4444"
          : "#10b981"
        : outcome === "CHAMPION"
          ? "#f59e0b"
          : isCancelled
            ? "#fb7185"
            : "#6366f1";

      return {
        id: n.node_id,
        position: p,
        data: {
          label: (
            <div className="w-[196px] text-left">
              <div className="flex items-center justify-between gap-1">
                <span className="truncate font-mono text-[11px] font-semibold" style={{ color: "var(--text-primary)" }}>
                  {n.node_id}
                </span>
                {n.protected && (
                  <span
                    className="inline-flex shrink-0 items-center gap-0.5 rounded px-1 py-0.5 text-[9px] font-semibold"
                    style={{
                      backgroundColor: isBlockedTarget ? "var(--danger-soft)" : "var(--success-soft)",
                      color: isBlockedTarget ? "var(--danger-text)" : "var(--success-text)",
                    }}
                    title="受保护门禁节点：不可绕过/取消"
                  >
                    <Lock className="h-2.5 w-2.5" />
                    门禁
                  </span>
                )}
                {outcome === "CHAMPION" && (
                  <span
                    className="shrink-0 rounded px-1 py-0.5 text-[9px] font-semibold"
                    style={{ backgroundColor: "var(--warn-soft)", color: "var(--warn-text)" }}
                  >
                    冠军
                  </span>
                )}
              </div>
              <div className="mt-1 flex flex-wrap items-center gap-1 text-[10px]" style={{ color: "var(--text-muted)" }}>
                <span>{n.agent_type || "actor"}</span>
                <span>· G{n.generation}</span>
                {rating && <span className="font-mono font-semibold">· {rating}</span>}
              </div>
              <div
                className="mt-1 text-[10px] font-medium"
                style={{
                  color: isCancelled
                    ? "var(--danger-text)"
                    : n.status === "COMPLETED"
                      ? "var(--success-text)"
                      : "var(--text-secondary)",
                }}
              >
                {isCancelled ? "已淘汰 / 取消" : n.status}
              </div>
            </div>
          ),
        },
        style: {
          backgroundColor: "var(--bg-surface)",
          border: `1.5px ${isCancelled ? "dashed" : "solid"} ${borderColor}`,
          borderRadius: "12px",
          padding: "8px 10px",
          opacity: isCancelled ? 0.65 : 1,
          boxShadow: outcome === "CHAMPION" ? "0 0 0 3px rgba(245, 158, 11, 0.2)" : undefined,
        },
      };
    });

    const edges: Edge[] = snapshot.edges
      .filter((e) => visibleNodeIds.has(e.from_node_id) && visibleNodeIds.has(e.to_node_id))
      .map((e) => {
        const meta = EDGE_COLORS[e.edge_type] ?? EDGE_COLORS.depends_on;
        return {
          id: e.id,
          source: e.from_node_id,
          target: e.to_node_id,
          animated: e.edge_type === "veto" || e.edge_type === "splice",
          style: {
            stroke: meta.color,
            strokeWidth: e.edge_type === "depends_on" ? 1.2 : 1.8,
            strokeDasharray: meta.dashed ? "5 4" : undefined,
          },
          markerEnd: { type: MarkerType.ArrowClosed, color: meta.color, width: 14, height: 14 },
        };
      });

    return { flowNodes: nodes, flowEdges: edges };
  }, [snapshot, visibleNodeIds, cancelledNodeIds, blockedNodeIds]);

  if (loading) {
    return (
      <div className="surface-card flex h-full items-center justify-center rounded-2xl text-xs" style={{ color: "var(--text-muted)" }}>
        正在加载动态 Actor 因果拓扑…
      </div>
    );
  }

  if (!snapshot || snapshot.nodes.length === 0) {
    return (
      <div className="surface-card flex h-full flex-col items-center justify-center gap-2 rounded-2xl p-6 text-center text-xs" style={{ color: "var(--text-muted)" }}>
        <Swords className="h-6 w-6 opacity-50" />
        <p>该工作流暂无动态 Actor 图数据（可在顶部点击「启动竞技场」体验运行时动态演进）。</p>
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col gap-3 overflow-hidden">
      {/* Top timeline replay scrubber */}
      <div className="surface-card flex flex-wrap items-center gap-3 rounded-2xl px-4 py-2.5 text-xs">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            className="btn-secondary inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-medium"
            onClick={() => {
              if (cursor >= maxSeq) setCursor(0);
              setPlaying((p) => !p);
            }}
          >
            {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
            {playing ? "暂停" : "回放"}
          </button>
          <button
            type="button"
            className="btn-secondary rounded-lg p-1"
            onClick={() => setCursor((c) => Math.min(maxSeq, c + 1))}
            title="单步前进"
          >
            <SkipForward className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            className="btn-secondary rounded-lg p-1"
            onClick={() => {
              setPlaying(false);
              setCursor(maxSeq);
            }}
            title="跳到终态"
          >
            <RotateCcw className="h-3.5 w-3.5" />
          </button>
        </div>

        <input
          type="range"
          min={0}
          max={maxSeq}
          value={cursor}
          onChange={(e) => {
            setPlaying(false);
            setCursor(Number(e.target.value));
          }}
          className="min-w-[140px] flex-1 accent-indigo-500"
        />

        <span className="num-tabular font-mono text-[11px]" style={{ color: "var(--text-secondary)" }}>
          事件 {cursor} / {maxSeq}
        </span>

        <div className="flex flex-wrap items-center gap-2 font-mono text-[10px]">
          <span className="rounded px-1.5 py-0.5" style={{ backgroundColor: "var(--bg-elevated)", color: "var(--text-secondary)" }}>
            节点 {snapshot.stats.total_nodes}
          </span>
          <span className="rounded px-1.5 py-0.5" style={{ backgroundColor: "var(--success-soft)", color: "var(--success-text)" }}>
            受保护门禁 {snapshot.stats.protected_nodes}
          </span>
          <span
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-semibold"
            style={{
              backgroundColor: snapshot.stats.guardrail_blocks > 0 ? "var(--danger-soft)" : "var(--bg-elevated)",
              color: snapshot.stats.guardrail_blocks > 0 ? "var(--danger-text)" : "var(--text-secondary)",
            }}
          >
            <ShieldAlert className="h-3 w-3" />
            护栏拦截 {snapshot.stats.guardrail_blocks}
          </span>
        </div>
      </div>

      {/* Canvas + causal event timeline */}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 xl:grid-cols-4">
        <div className="surface-card relative min-h-[340px] overflow-hidden rounded-2xl xl:col-span-3">
          <ReactFlow
            nodes={flowNodes}
            edges={flowEdges}
            fitView
            nodesDraggable={false}
            proOptions={{ hideAttribution: true }}
          >
            <Background gap={18} size={1} />
            <Controls showInteractive={false} />
          </ReactFlow>
          {/* Legend */}
          <div
            className="pointer-events-none absolute bottom-3 left-3 flex flex-wrap gap-2 rounded-xl border px-2.5 py-1.5 text-[10px]"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-subtle)",
              color: "var(--text-secondary)",
            }}
          >
            {Object.entries(EDGE_COLORS).map(([k, v]) => (
              <span key={k} className="inline-flex items-center gap-1">
                <span className="h-1.5 w-3 rounded-full" style={{ backgroundColor: v.color }} />
                {v.label}
              </span>
            ))}
          </div>
        </div>

        <div className="surface-card flex min-h-0 flex-col overflow-hidden rounded-2xl">
          <div
            className="border-b px-3.5 py-2.5 text-xs font-semibold"
            style={{ borderColor: "var(--border-subtle)", color: "var(--text-primary)" }}
          >
            因果事件时间轴
          </div>
          <div className="flex-1 space-y-1.5 overflow-y-auto p-3">
            {visibleEvents.length === 0 ? (
              <p className="text-[11px]" style={{ color: "var(--text-muted)" }}>
                拖动滑块或点击「回放」查看动态演进过程。
              </p>
            ) : (
              visibleEvents
                .slice()
                .reverse()
                .map((ev) => {
                  const isBlock = ev.event_type === "guardrail_blocked";
                  const isCancel = ev.event_type === "node_cancelled";
                  return (
                    <div
                      key={ev.id}
                      className="rounded-xl border p-2 text-[11px]"
                      style={{
                        borderColor: isBlock
                          ? "var(--danger-border)"
                          : isCancel
                            ? "var(--warn-border)"
                            : "var(--border-subtle)",
                        backgroundColor: isBlock
                          ? "var(--danger-soft)"
                          : "var(--bg-elevated)",
                      }}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span
                          className="font-semibold"
                          style={{ color: isBlock ? "var(--danger-text)" : "var(--text-primary)" }}
                        >
                          #{ev.seq} {EVENT_LABELS[ev.event_type] || ev.event_type}
                        </span>
                      </div>
                      <div className="mt-0.5 truncate font-mono text-[10px]" style={{ color: "var(--text-muted)" }}>
                        {ev.actor_node_id || "system"}
                        {ev.target_node_id ? ` → ${ev.target_node_id}` : ""}
                      </div>
                      {isBlock && (
                        <p className="mt-1 text-[10px]" style={{ color: "var(--danger-text)" }}>
                          {String(ev.payload?.message || ev.payload?.code || "违反硬护栏")}
                        </p>
                      )}
                      {isCancel && ev.payload?.reason ? (
                        <p className="mt-1 text-[10px]" style={{ color: "var(--text-secondary)" }}>
                          {String(ev.payload.reason)}
                        </p>
                      ) : null}
                    </div>
                  );
                })
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
