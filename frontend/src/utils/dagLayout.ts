import { MarkerType, Position, type BuiltInEdge, type Edge, type Node } from "@xyflow/react";
import type {
  DagNodeSpec,
  MergedNodeState,
  TraceNodeSummary,
  WorkflowDag,
} from "../types/api";

export type DagDirection = "LR" | "TB";
export type DagDensity = "detailed" | "compact";

export interface AgentNodeData extends Record<string, unknown> {
  spec: DagNodeSpec;
  state: MergedNodeState;
  trace?: TraceNodeSummary;
  isCritical: boolean;
  isSelected: boolean;
  isDimmed: boolean;
  isChainHighlighted: boolean;
  hasPendingApproval: boolean;
  density: DagDensity;
  direction: DagDirection;
}

export interface DagLayoutOptions {
  direction?: DagDirection;
  density?: DagDensity;
  hoveredNodeId?: string | null;
  highlightCriticalOnly?: boolean;
}

function collectCausalChain(specs: DagNodeSpec[], startId: string): {
  nodeIds: Set<string>;
  edgeKeys: Set<string>;
} {
  const parents = new Map<string, string[]>();
  const children = new Map<string, string[]>();
  const valid = new Set(specs.map((s) => s.id));

  for (const s of specs) {
    for (const dep of s.depends_on ?? []) {
      if (!valid.has(dep)) continue;
      const pList = parents.get(s.id) ?? [];
      pList.push(dep);
      parents.set(s.id, pList);

      const cList = children.get(dep) ?? [];
      cList.push(s.id);
      children.set(dep, cList);
    }
  }

  const nodeIds = new Set<string>([startId]);
  const edgeKeys = new Set<string>();

  const upQueue = [startId];
  while (upQueue.length > 0) {
    const cur = upQueue.shift()!;
    for (const p of parents.get(cur) ?? []) {
      edgeKeys.add(`${p}->${cur}`);
      if (!nodeIds.has(p)) {
        nodeIds.add(p);
        upQueue.push(p);
      }
    }
  }

  const downQueue = [startId];
  while (downQueue.length > 0) {
    const cur = downQueue.shift()!;
    for (const c of children.get(cur) ?? []) {
      edgeKeys.add(`${cur}->${c}`);
      if (!nodeIds.has(c)) {
        nodeIds.add(c);
        downQueue.push(c);
      }
    }
  }

  return { nodeIds, edgeKeys };
}

/**
 * Deterministic layered DAG layout supporting horizontal (LR) and vertical (TB)
 * orientation, node density modes, and hover causal-chain highlighting.
 */
export function buildDagFlowElements(
  dag: WorkflowDag | null | undefined,
  nodeStates: Record<string, MergedNodeState>,
  traceByNode: Record<string, TraceNodeSummary>,
  criticalPath: string[],
  selectedNodeId: string | null,
  pendingApprovalNodes: Set<string>,
  options: DagLayoutOptions = {}
): { nodes: Node<AgentNodeData>[]; edges: Edge[] } {
  const specs = dag?.nodes ?? [];
  if (specs.length === 0) {
    return { nodes: [], edges: [] };
  }

  const direction: DagDirection = options.direction ?? "LR";
  const density: DagDensity = options.density ?? "detailed";
  const hoveredNodeId = options.hoveredNodeId ?? null;
  const highlightCriticalOnly = options.highlightCriticalOnly ?? false;

  const nodeW = density === "compact" ? 236 : 292;
  const nodeH = density === "compact" ? 78 : 124;
  const xGap = direction === "LR" ? 84 : 54;
  const yGap = direction === "LR" ? 68 : 78;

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
  const criticalSet = new Set(criticalPath);
  const criticalEdges = new Set<string>();
  for (let i = 0; i + 1 < criticalPath.length; i += 1) {
    criticalEdges.add(`${criticalPath[i]}->${criticalPath[i + 1]}`);
  }

  const chain = hoveredNodeId && byId.has(hoveredNodeId) ? collectCausalChain(specs, hoveredNodeId) : null;

  const nodes: Node<AgentNodeData>[] = [];
  const totalCrossSpan =
    direction === "LR"
      ? maxLayerSize * (nodeH + yGap) - yGap
      : maxLayerSize * (nodeW + xGap) - xGap;

  for (const [depth, layerSpecs] of Array.from(layers.entries()).sort((a, b) => a[0] - b[0])) {
    const layerCrossSpan =
      direction === "LR"
        ? layerSpecs.length * (nodeH + yGap) - yGap
        : layerSpecs.length * (nodeW + xGap) - xGap;
    const crossStart = (totalCrossSpan - layerCrossSpan) / 2;

    layerSpecs.forEach((spec, idx) => {
      const state: MergedNodeState = nodeStates[spec.id] ?? {
        node_id: spec.id,
        status: "UNSCHEDULED",
        attempt: 0,
        latest_task_id: null,
        answer: null,
      };
      const isCritical = criticalSet.has(spec.id);
      const isChainHighlighted = chain ? chain.nodeIds.has(spec.id) : false;
      const isDimmed = chain
        ? !chain.nodeIds.has(spec.id)
        : highlightCriticalOnly && criticalSet.size > 0
          ? !isCritical
          : false;

      const x =
        direction === "LR"
          ? depth * (nodeW + xGap) + 40
          : crossStart + idx * (nodeW + xGap) + 40;
      const y =
        direction === "LR"
          ? crossStart + idx * (nodeH + yGap) + 40
          : depth * (nodeH + yGap) + 40;

      nodes.push({
        id: spec.id,
        type: "agentNode",
        position: { x, y },
        width: nodeW,
        height: nodeH,
        initialWidth: nodeW,
        initialHeight: nodeH,
        sourcePosition: direction === "LR" ? Position.Right : Position.Bottom,
        targetPosition: direction === "LR" ? Position.Left : Position.Top,
        data: {
          spec,
          state,
          trace: traceByNode[spec.id],
          isCritical,
          isSelected: selectedNodeId === spec.id,
          isDimmed,
          isChainHighlighted: Boolean(chain && isChainHighlighted && hoveredNodeId !== spec.id),
          hasPendingApproval: pendingApprovalNodes.has(spec.id),
          density,
          direction,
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
      const sourceState = nodeStates[dep]?.status;
      const isRunning = targetState === "RUNNING" || targetState === "PENDING";
      const isDone = sourceState === "COMPLETED" && targetState === "COMPLETED";
      const inChain = chain ? chain.edgeKeys.has(edgeKey) : false;
      const dimmed = chain
        ? !inChain
        : highlightCriticalOnly && criticalEdges.size > 0
          ? !isCrit
          : false;

      const stroke = isCrit
        ? "var(--warn)"
        : inChain
          ? "var(--accent)"
          : isRunning
            ? "var(--info)"
            : isDone
              ? "var(--accent-border)"
              : "var(--edge-muted)";

      edges.push({
        id: edgeKey,
        source: dep,
        target: spec.id,
        type: "smoothstep",
        animated: (isRunning || inChain) && !dimmed,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          width: 14,
          height: 14,
          color: isCrit ? "#e0a03a" : inChain ? "#2db597" : isRunning ? "#4ba3c3" : "#6c665c",
        },
        style: {
          stroke,
          strokeWidth: isCrit || inChain ? 2.4 : isRunning ? 2 : 1.5,
          opacity: dimmed ? 0.16 : 1,
          transition: "opacity 160ms ease, stroke 160ms ease",
        },
      });
    }

    // Critic–Revise dashed feedback edge
    if (spec.revise_target && byId.has(spec.revise_target)) {
      const targetRev = nodeStates[spec.revise_target]?.revision_round ?? 0;
      const dimmed = chain
        ? !(chain.nodeIds.has(spec.id) && chain.nodeIds.has(spec.revise_target))
        : highlightCriticalOnly && criticalEdges.size > 0;
      const reviseEdge: BuiltInEdge = {
        id: `revise:${spec.id}->${spec.revise_target}`,
        source: spec.id,
        target: spec.revise_target,
        sourceHandle: "revise-source",
        targetHandle: "revise-target",
        type: "smoothstep",
        pathOptions: { offset: 34, borderRadius: 16 },
        animated: targetRev > 0 && !dimmed,
        label:
          targetRev > 0
            ? `返修 R${targetRev}/${spec.max_revisions ?? 2}`
            : `审校返修 ≤${spec.max_revisions ?? 2}`,
        labelStyle: {
          fill: "#e0a03a",
          fontSize: 10,
          fontWeight: 600,
          fontFamily: "JetBrains Mono, monospace",
        },
        labelBgStyle: { fill: "var(--bg-surface)", fillOpacity: 0.96, stroke: "var(--warn-border)" },
        labelBgBorderRadius: 6,
        labelBgPadding: [6, 3] as [number, number],
        markerEnd: {
          type: MarkerType.ArrowClosed,
          width: 13,
          height: 13,
          color: "#e0a03a",
        },
        style: {
          stroke: "var(--warn)",
          strokeWidth: 1.6,
          strokeDasharray: "5 4",
          opacity: dimmed ? 0.14 : 0.92,
          transition: "opacity 160ms ease",
        },
      };
      edges.push(reviseEdge);
    }
  }

  return { nodes, edges };
}
