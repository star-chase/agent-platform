import type { Edge, Node } from "@xyflow/react";
import type {
  DagNodeSpec,
  MergedNodeState,
  TraceNodeSummary,
  WorkflowDag,
} from "../types/api";

export interface AgentNodeData extends Record<string, unknown> {
  spec: DagNodeSpec;
  state: MergedNodeState;
  trace?: TraceNodeSummary;
  isCritical: boolean;
  isSelected: boolean;
  hasPendingApproval: boolean;
}

const NODE_WIDTH = 250;
const NODE_HEIGHT = 116;
const X_GAP = 86;
const Y_GAP = 72;

/**
 * 确定性拓扑分层布局（左 -> 右）：
 * 按最长上游深度分层，同一层的并行分支垂直居中对齐，确保 DAG 结构一眼可读。
 */
export function buildDagFlowElements(
  dag: WorkflowDag | null | undefined,
  nodeStates: Record<string, MergedNodeState>,
  traceByNode: Record<string, TraceNodeSummary>,
  criticalPath: string[],
  selectedNodeId: string | null,
  pendingApprovalNodes: Set<string>
): { nodes: Node<AgentNodeData>[]; edges: Edge[] } {
  const specs = dag?.nodes ?? [];
  if (specs.length === 0) {
    return { nodes: [], edges: [] };
  }

  const byId = new Map(specs.map((n) => [n.id, n]));
  const depthMemo = new Map<string, number>();
  const visiting = new Set<string>();

  const getDepth = (id: string): number => {
    const cached = depthMemo.get(id);
    if (cached !== undefined) return cached;
    if (visiting.has(id)) return 0;
    visiting.add(id);
    const deps = byId.get(id)?.depends_on ?? [];
    let depth = 0;
    for (const dep of deps) {
      if (byId.has(dep)) {
        depth = Math.max(depth, getDepth(dep) + 1);
      }
    }
    visiting.delete(id);
    depthMemo.set(id, depth);
    return depth;
  };

  const layers = new Map<number, DagNodeSpec[]>();
  for (const spec of specs) {
    const d = getDepth(spec.id);
    const list = layers.get(d) ?? [];
    list.push(spec);
    layers.set(d, list);
  }

  const maxLayerSize = Math.max(...Array.from(layers.values(), (arr) => arr.length), 1);
  const totalHeight = maxLayerSize * (NODE_HEIGHT + Y_GAP) - Y_GAP;
  const criticalSet = new Set(criticalPath);
  const criticalEdges = new Set<string>();
  for (let i = 0; i + 1 < criticalPath.length; i += 1) {
    criticalEdges.add(`${criticalPath[i]}->${criticalPath[i + 1]}`);
  }

  const nodes: Node<AgentNodeData>[] = [];
  for (const [depth, layerSpecs] of Array.from(layers.entries()).sort((a, b) => a[0] - b[0])) {
    const layerHeight = layerSpecs.length * (NODE_HEIGHT + Y_GAP) - Y_GAP;
    const startY = (totalHeight - layerHeight) / 2;

    layerSpecs.forEach((spec, idx) => {
      const state: MergedNodeState = nodeStates[spec.id] ?? {
        node_id: spec.id,
        status: "UNSCHEDULED",
        attempt: 0,
        latest_task_id: null,
        answer: null,
      };
      nodes.push({
        id: spec.id,
        type: "agentNode",
        position: {
          x: depth * (NODE_WIDTH + X_GAP) + 32,
          y: startY + idx * (NODE_HEIGHT + Y_GAP) + 28,
        },
        data: {
          spec,
          state,
          trace: traceByNode[spec.id],
          isCritical: criticalSet.has(spec.id),
          isSelected: selectedNodeId === spec.id,
          hasPendingApproval: pendingApprovalNodes.has(spec.id),
        },
      });
    });
  }

  const edges: Edge[] = [];
  for (const spec of specs) {
    for (const dep of spec.depends_on ?? []) {
      if (!byId.has(dep)) continue;
      const edgeKey = `${dep}->${spec.id}`;
      const isCrit = criticalEdges.has(edgeKey);
      const targetState = nodeStates[spec.id]?.status;
      const isRunning = targetState === "RUNNING" || targetState === "PENDING";
      edges.push({
        id: edgeKey,
        source: dep,
        target: spec.id,
        animated: isRunning || isCrit,
        style: {
          stroke: isCrit ? "#f59e0b" : isRunning ? "#6366f1" : "#334155",
          strokeWidth: isCrit ? 2.5 : 1.75,
        },
      });
    }
    // Phase 5：绘制 Critic–Revise 审校打回虚线反馈边
    if (spec.revise_target && byId.has(spec.revise_target)) {
      const targetRev = nodeStates[spec.revise_target]?.revision_round ?? 0;
      edges.push({
        id: `revise:${spec.id}->${spec.revise_target}`,
        source: spec.id,
        target: spec.revise_target,
        type: "smoothstep",
        animated: targetRev > 0,
        label:
          targetRev > 0
            ? `Revise R${targetRev}/${spec.max_revisions ?? 2}`
            : `Revise ≤${spec.max_revisions ?? 2}`,
        labelStyle: { fill: "#fbbf24", fontSize: 10, fontFamily: "monospace" },
        labelBgStyle: { fill: "#0f172a", fillOpacity: 0.9 },
        labelBgPadding: [4, 2] as [number, number],
        style: {
          stroke: "#f59e0b",
          strokeWidth: 1.5,
          strokeDasharray: "5 4",
        },
      });
    }
  }

  return { nodes, edges };
}
