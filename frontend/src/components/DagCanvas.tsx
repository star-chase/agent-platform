import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type NodeProps,
  type NodeTypes,
} from "@xyflow/react";
import {
  ArrowDownUp,
  ArrowLeftRight,
  Flame,
  Info,
  Maximize2,
  Minimize2,
  Rows3,
  ShieldAlert,
} from "lucide-react";
import type {
  MergedNodeState,
  TraceNodeSummary,
  WorkflowDag,
} from "../types/api";
import {
  buildDagFlowElements,
  type AgentNodeData,
  type DagDensity,
  type DagDirection,
} from "../utils/dagLayout";
import { getRoleMeta, RoleBadge, StatusBadge, formatMs, formatTokens } from "./StatusBadge";

function AgentDagNode({ data }: NodeProps) {
  const {
    spec,
    state,
    trace,
    isCritical,
    isSelected,
    isDimmed,
    isChainHighlighted,
    hasPendingApproval,
    density,
    direction,
  } = data as AgentNodeData;

  const isRunning = state.status === "RUNNING";
  const isWaitingApproval = hasPendingApproval || state.status === "WAITING_APPROVAL";
  const isError = state.status === "FAILED" || state.status === "BUDGET_EXCEEDED";
  const roleMeta = getRoleMeta(spec.agent_type);
  const RoleIcon = roleMeta.icon;

  const borderColor = isSelected
    ? "var(--accent)"
    : isWaitingApproval
      ? "var(--warn)"
      : isCritical
        ? "var(--warn-border)"
        : isError
          ? "var(--danger-border)"
          : isChainHighlighted
            ? "var(--accent-border)"
            : state.status === "COMPLETED"
              ? "var(--success-border)"
              : "var(--border-default)";

  const shadow = isSelected
    ? "0 0 0 3px var(--accent-soft), var(--shadow-md)"
    : isWaitingApproval
      ? "0 0 0 2px var(--warn-soft), var(--shadow-sm)"
      : "var(--shadow-sm)";

  const targetPos = direction === "LR" ? Position.Left : Position.Top;
  const sourcePos = direction === "LR" ? Position.Right : Position.Bottom;
  const isCompact = density === "compact";

  return (
    <div
      className={`group relative overflow-hidden rounded-xl border text-left transition-all duration-150 ${
        isCompact ? "w-[236px] px-3 py-2.5" : "w-[292px] px-3.5 py-3"
      }`}
      style={{
        backgroundColor: "var(--bg-surface)",
        borderColor,
        boxShadow: shadow,
        opacity: isDimmed ? 0.28 : 1,
      }}
    >
      <Handle
        type="target"
        position={targetPos}
        className="!h-2.5 !w-2.5 !border-2 transition-transform group-hover:scale-125"
        style={{
          backgroundColor: "var(--text-muted)",
          borderColor: "var(--bg-surface)",
        }}
      />

      {/* Top row: Role icon + node ID + status */}
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <span
            className="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg border"
            style={{
              backgroundColor: roleMeta.bg,
              borderColor: roleMeta.border,
              color: roleMeta.text,
            }}
          >
            <RoleIcon className="h-3.5 w-3.5" />
          </span>
          <span
            className="truncate font-mono text-xs font-semibold tracking-tight"
            style={{ color: "var(--text-primary)" }}
          >
            {spec.id}
          </span>
        </div>
        <StatusBadge status={state.status} compact />
      </div>

      {/* Description (detailed mode) */}
      {!isCompact && (
        <p
          className="mt-2 line-clamp-2 text-[11px] leading-relaxed"
          style={{ color: "var(--text-secondary)" }}
        >
          {spec.description}
        </p>
      )}

      {/* Footer telemetry row */}
      <div
        className={`flex flex-wrap items-center justify-between gap-1.5 ${
          isCompact ? "mt-2 pt-1.5" : "mt-2.5 pt-2"
        } border-t`}
        style={{ borderColor: "var(--border-subtle)" }}
      >
        <div className="flex items-center gap-1">
          <RoleBadge role={spec.agent_type} showIcon={false} />
          {(state.revision_round ?? 0) > 0 && (
            <span
              title="Critic-Revise 修订轮次"
              className="num-tabular rounded border px-1.5 py-0.5 font-mono text-[10px] font-medium"
              style={{
                backgroundColor: "var(--warn-soft)",
                borderColor: "var(--warn-border)",
                color: "var(--warn-text)",
              }}
            >
              R{state.revision_round}
            </span>
          )}
          {state.attempt > 1 && (
            <span
              className="num-tabular rounded border px-1.5 py-0.5 font-mono text-[10px]"
              style={{
                backgroundColor: "var(--bg-elevated)",
                borderColor: "var(--border-subtle)",
                color: "var(--text-secondary)",
              }}
            >
              #{state.attempt}
            </span>
          )}
          {(spec.requires_approval || hasPendingApproval) && (
            <span
              title="需人工审批 (HITL)"
              className="inline-flex items-center gap-0.5 rounded border px-1 py-0.5 text-[10px] font-medium"
              style={{
                backgroundColor: "var(--warn-soft)",
                borderColor: "var(--warn-border)",
                color: "var(--warn-text)",
              }}
            >
              <ShieldAlert className="h-2.5 w-2.5" />
              HITL
            </span>
          )}
        </div>

        <div
          className="num-tabular flex items-center gap-1.5 font-mono text-[10px]"
          style={{ color: "var(--text-muted)" }}
        >
          {isCritical && (
            <span title="关键路径节点" style={{ color: "var(--warn)" }}>
              <Flame className="h-3 w-3" />
            </span>
          )}
          {trace ? (
            <>
              <span>{formatMs(trace.duration_ms)}</span>
              <span>{formatTokens(trace.input_tokens + trace.output_tokens)}t</span>
            </>
          ) : (
            <span>—</span>
          )}
        </div>
      </div>

      {/* Subtle bottom progress shimmer while actively running */}
      {isRunning && (
        <div
          className="running-shimmer absolute bottom-0 left-0 right-0 h-[2px] overflow-hidden"
          style={{ backgroundColor: "var(--info-soft)" }}
        />
      )}

      <Handle
        type="source"
        position={sourcePos}
        className="!h-2.5 !w-2.5 !border-2 transition-transform group-hover:scale-125"
        style={{
          backgroundColor: "var(--accent)",
          borderColor: "var(--bg-surface)",
        }}
      />
      <Handle
        id="revise-source"
        type="source"
        position={direction === "LR" ? Position.Bottom : Position.Right}
        className="!h-2 !w-2 !border-0 !opacity-0"
      />
      <Handle
        id="revise-target"
        type="target"
        position={direction === "LR" ? Position.Bottom : Position.Right}
        className="!h-2 !w-2 !border-0 !opacity-0"
      />
    </div>
  );
}

const NODE_TYPES: NodeTypes = {
  agentNode: AgentDagNode,
};

interface DagCanvasProps {
  dag: WorkflowDag | null | undefined;
  nodeStates: Record<string, MergedNodeState>;
  traceByNode: Record<string, TraceNodeSummary>;
  criticalPath: string[];
  selectedNodeId: string | null;
  pendingApprovalNodes: Set<string>;
  onSelectNode: (nodeId: string) => void;
}

function DagCanvasInner({
  dag,
  nodeStates,
  traceByNode,
  criticalPath,
  selectedNodeId,
  pendingApprovalNodes,
  onSelectNode,
}: DagCanvasProps) {
  const { fitView } = useReactFlow();
  const [direction, setDirection] = useState<DagDirection>("LR");
  const [density, setDensity] = useState<DagDensity>("detailed");
  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null);
  const [criticalOnly, setCriticalOnly] = useState(false);
  const [legendOpen, setLegendOpen] = useState(false);

  const { nodes, edges } = useMemo(
    () =>
      buildDagFlowElements(
        dag,
        nodeStates,
        traceByNode,
        criticalPath,
        selectedNodeId,
        pendingApprovalNodes,
        {
          direction,
          density,
          hoveredNodeId,
          highlightCriticalOnly: criticalOnly,
        }
      ),
    [
      dag,
      nodeStates,
      traceByNode,
      criticalPath,
      selectedNodeId,
      pendingApprovalNodes,
      direction,
      density,
      hoveredNodeId,
      criticalOnly,
    ]
  );

  // Re-fit smoothly when layout orientation or node density changes
  useEffect(() => {
    const t = window.setTimeout(() => {
      void fitView({ padding: 0.22, duration: 280 });
    }, 40);
    return () => window.clearTimeout(t);
  }, [direction, density, dag, fitView]);

  const handleFit = useCallback(() => {
    void fitView({ padding: 0.22, duration: 260 });
  }, [fitView]);

  if (!dag || dag.nodes.length === 0) {
    return (
      <div
        className="flex h-full flex-col items-center justify-center rounded-2xl border border-dashed p-8 text-center"
        style={{
          borderColor: "var(--border-default)",
          backgroundColor: "var(--bg-surface)",
          color: "var(--text-muted)",
        }}
      >
        <p className="text-sm font-medium" style={{ color: "var(--text-secondary)" }}>
          当前工作流尚无 DAG 节点
        </p>
        <p className="mt-1 text-xs">任务可能仍在规划中，完成后拓扑图会自动刷新。</p>
      </div>
    );
  }

  return (
    <div
      className="relative h-full w-full overflow-hidden rounded-2xl border"
      style={{
        borderColor: "var(--border-default)",
        backgroundColor: "var(--bg-dag)",
        boxShadow: "var(--shadow-sm)",
      }}
    >
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        onNodeClick={(_, node) => onSelectNode(node.id)}
        onNodeMouseEnter={(_, node) => setHoveredNodeId(node.id)}
        onNodeMouseLeave={() => setHoveredNodeId(null)}
        onPaneClick={() => setHoveredNodeId(null)}
        fitView
        fitViewOptions={{ padding: 0.24 }}
        minZoom={0.3}
        maxZoom={1.6}
        proOptions={{ hideAttribution: true }}
      >
        <Background
          variant={BackgroundVariant.Dots}
          color="var(--dag-dot)"
          gap={20}
          size={1.25}
        />
        <Controls position="bottom-left" showInteractive={false} />
        <MiniMap
          position="bottom-right"
          pannable
          zoomable
          nodeStrokeWidth={2}
          nodeStrokeColor="transparent"
          nodeColor={(n) => {
            const st = (n.data as AgentNodeData)?.state?.status;
            if (st === "COMPLETED") return "#3cb87e";
            if (st === "RUNNING") return "#4ba3c3";
            if (st === "WAITING_APPROVAL") return "#e0a03a";
            if (st === "FAILED" || st === "BUDGET_EXCEEDED") return "#e06055";
            return "#8a8275";
          }}
          maskColor="var(--minimap-mask)"
          style={{
            width: 152,
            height: 96,
            backgroundColor: "var(--minimap-bg)",
            border: "1px solid var(--border-default)",
          }}
        />
      </ReactFlow>

      {/* Single non-overlapping overlay header row: collapsible legend + floating toolbar */}
      <div className="pointer-events-none absolute left-3 right-3 top-3 flex flex-wrap items-start justify-between gap-2">
        <div className="pointer-events-auto">
          {legendOpen ? (
            <div
              className="surface-glass flex flex-wrap items-center gap-3 rounded-xl px-3 py-1.5 text-[11px] shadow-md"
              style={{ color: "var(--text-secondary)" }}
            >
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full" style={{ backgroundColor: "var(--warn)" }} />
                关键路径
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full" style={{ backgroundColor: "var(--info)" }} />
                执行中
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full" style={{ backgroundColor: "var(--success)" }} />
                已完成
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span
                  className="inline-block w-3 border-t border-dashed"
                  style={{ borderColor: "var(--warn)" }}
                />
                返修边
              </span>
              <span className="hidden md:inline" style={{ color: "var(--text-muted)" }}>
                悬停高亮上下游 · 点击查看轨迹
              </span>
              <button
                type="button"
                onClick={() => setLegendOpen(false)}
                className="btn-ghost rounded p-0.5"
                title="收起图例"
                aria-label="收起图例"
              >
                <Minimize2 className="h-3 w-3" />
              </button>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => setLegendOpen(true)}
              className="surface-glass btn-ghost inline-flex items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-[11px] font-medium shadow-md"
            >
              <Info className="h-3.5 w-3.5" />
              图例
            </button>
          )}
        </div>

        <div className="surface-glass pointer-events-auto flex items-center gap-1 rounded-xl p-1 shadow-md">
          <button
            type="button"
            onClick={() => setDirection((d) => (d === "LR" ? "TB" : "LR"))}
            className="btn-ghost inline-flex items-center gap-1 rounded-lg px-2 py-1.5 text-[11px] font-medium"
            title={direction === "LR" ? "切换为纵向布局 (TB)" : "切换为横向布局 (LR)"}
          >
            {direction === "LR" ? (
              <>
                <ArrowLeftRight className="h-3.5 w-3.5" />
                横向
              </>
            ) : (
              <>
                <ArrowDownUp className="h-3.5 w-3.5" />
                纵向
              </>
            )}
          </button>

          <button
            type="button"
            onClick={() => setDensity((d) => (d === "detailed" ? "compact" : "detailed"))}
            className="btn-ghost inline-flex items-center gap-1 rounded-lg px-2 py-1.5 text-[11px] font-medium"
            title="切换节点信息密度"
          >
            <Rows3 className="h-3.5 w-3.5" />
            {density === "detailed" ? "详细" : "精简"}
          </button>

          {criticalPath.length > 0 && (
            <button
              type="button"
              onClick={() => setCriticalOnly((v) => !v)}
              className="inline-flex items-center gap-1 rounded-lg border px-2 py-1.5 text-[11px] font-medium transition-colors"
              style={{
                backgroundColor: criticalOnly ? "var(--warn-soft)" : "transparent",
                borderColor: criticalOnly ? "var(--warn-border)" : "transparent",
                color: criticalOnly ? "var(--warn-text)" : "var(--text-secondary)",
              }}
              title="仅高亮关键路径"
            >
              <Flame className="h-3.5 w-3.5" />
              关键路径
            </button>
          )}

          <div className="mx-0.5 h-4 w-px" style={{ backgroundColor: "var(--border-subtle)" }} />

          <button
            type="button"
            onClick={handleFit}
            className="btn-ghost rounded-lg p-1.5"
            title="自适应居中画布"
            aria-label="自适应居中画布"
          >
            <Maximize2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
    </div>
  );
}

export function DagCanvas(props: DagCanvasProps) {
  return (
    <ReactFlowProvider>
      <DagCanvasInner {...props} />
    </ReactFlowProvider>
  );
}
