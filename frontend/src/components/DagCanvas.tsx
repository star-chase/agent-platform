import { useMemo } from "react";
import {
  Background,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  type NodeProps,
  type NodeTypes,
} from "@xyflow/react";
import { Flame, ShieldAlert } from "lucide-react";
import type {
  MergedNodeState,
  TraceNodeSummary,
  WorkflowDag,
} from "../types/api";
import { buildDagFlowElements, type AgentNodeData } from "../utils/dagLayout";
import { RoleBadge, StatusBadge, formatMs, formatTokens } from "./StatusBadge";

function AgentDagNode({ data }: NodeProps) {
  const { spec, state, trace, isCritical, isSelected, hasPendingApproval } =
    data as AgentNodeData;

  const borderClass = isSelected
    ? "border-indigo-400 ring-2 ring-indigo-500/35 shadow-lg shadow-indigo-950/60"
    : hasPendingApproval || state.status === "WAITING_APPROVAL"
      ? "border-amber-400/75 ring-1 ring-amber-400/30"
      : isCritical
        ? "border-amber-500/60"
        : state.status === "FAILED" || state.status === "BUDGET_EXCEEDED"
          ? "border-rose-500/60"
          : state.status === "COMPLETED"
            ? "border-emerald-500/40"
            : "border-slate-700/80";

  return (
    <div
      className={`w-[250px] rounded-xl border bg-slate-900/95 px-3.5 py-3 text-left transition-colors hover:border-slate-500 ${borderClass}`}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!h-2.5 !w-2.5 !border-slate-900 !bg-slate-500"
      />

      <div className="flex items-center justify-between gap-2">
        <span className="truncate font-mono text-xs font-semibold text-slate-100">
          {spec.id}
        </span>
        <StatusBadge status={state.status} compact />
      </div>

      <p className="mt-1.5 line-clamp-2 text-[11px] leading-relaxed text-slate-400">
        {spec.description}
      </p>

      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-1.5 border-t border-slate-800/90 pt-2">
        <div className="flex items-center gap-1.5">
          <RoleBadge role={spec.agent_type} />
          {(state.revision_round ?? 0) > 0 && (
            <span
              title="Critic-Revise 修订轮次"
              className="num-tabular rounded bg-amber-500/20 px-1.5 py-0.5 font-mono text-[10px] text-amber-200"
            >
              R{state.revision_round}
            </span>
          )}
          {state.attempt > 1 && (
            <span className="num-tabular rounded bg-slate-700/70 px-1.5 py-0.5 font-mono text-[10px] text-slate-200">
              #{state.attempt}
            </span>
          )}
          {(spec.requires_approval || hasPendingApproval) && (
            <span
              title="需人工审批"
              className="inline-flex items-center gap-0.5 rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300"
            >
              <ShieldAlert className="h-3 w-3" />
              HITL
            </span>
          )}
        </div>

        <div className="flex items-center gap-2 font-mono text-[10px] text-slate-400">
          {isCritical && (
            <span
              title="关键路径节点"
              className="inline-flex items-center gap-0.5 text-amber-400"
            >
              <Flame className="h-3 w-3" />
            </span>
          )}
          {trace && (
            <>
              <span>{formatMs(trace.duration_ms)}</span>
              <span>{formatTokens(trace.input_tokens + trace.output_tokens)} tok</span>
            </>
          )}
        </div>
      </div>

      <Handle
        type="source"
        position={Position.Right}
        className="!h-2.5 !w-2.5 !border-slate-900 !bg-indigo-400"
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

export function DagCanvas({
  dag,
  nodeStates,
  traceByNode,
  criticalPath,
  selectedNodeId,
  pendingApprovalNodes,
  onSelectNode,
}: DagCanvasProps) {
  const { nodes, edges } = useMemo(
    () =>
      buildDagFlowElements(
        dag,
        nodeStates,
        traceByNode,
        criticalPath,
        selectedNodeId,
        pendingApprovalNodes
      ),
    [dag, nodeStates, traceByNode, criticalPath, selectedNodeId, pendingApprovalNodes]
  );

  if (!dag || dag.nodes.length === 0) {
    return (
      <div className="flex h-full items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/60 text-sm text-slate-400">
        当前 Workflow 尚无 DAG 节点（可能仍在规划中或为空图）
      </div>
    );
  }

  return (
    <div className="relative h-full w-full overflow-hidden rounded-xl border border-slate-800/90 bg-[#090e1a]">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        onNodeClick={(_, node) => onSelectNode(node.id)}
        fitView
        fitViewOptions={{ padding: 0.2 }}
        minZoom={0.35}
        maxZoom={1.5}
        proOptions={{ hideAttribution: true }}
      >
        <Background color="#1e293b" gap={22} size={1} />
        <Controls position="bottom-left" />
        <MiniMap
          position="bottom-right"
          pannable
          zoomable
          nodeColor={(n) => {
            const st = (n.data as AgentNodeData)?.state?.status;
            if (st === "COMPLETED") return "#10b981";
            if (st === "RUNNING") return "#6366f1";
            if (st === "WAITING_APPROVAL") return "#f59e0b";
            if (st === "FAILED" || st === "BUDGET_EXCEEDED") return "#f43f5e";
            return "#475569";
          }}
          maskColor="rgba(2, 6, 23, 0.75)"
          style={{ backgroundColor: "#0f172a", border: "1px solid #1e293b" }}
        />
      </ReactFlow>

      <div className="pointer-events-none absolute left-3 top-3 flex items-center gap-3 rounded-lg border border-slate-800 bg-slate-950/85 px-3 py-1.5 text-[11px] text-slate-400 backdrop-blur">
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-amber-400" />
          关键路径
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-indigo-400" />
          执行中
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-emerald-400" />
          已完成
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block w-3 border-t border-dashed border-amber-400" />
          审校返修边
        </span>
        <span className="text-slate-500">点击节点查看工具调用步骤</span>
      </div>
    </div>
  );
}
