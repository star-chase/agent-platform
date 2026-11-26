import { useState } from "react";
import { Check, ShieldAlert, X } from "lucide-react";
import { decideApproval } from "../api/client";
import type { ApprovalItem } from "../types/api";

interface ApprovalPanelProps {
  approvals: ApprovalItem[];
  activeWorkflowId: string | null;
  onDecided: () => void;
  onSelectWorkflow: (workflowId: string) => void;
}

function ApprovalCard({
  item,
  onDecided,
  onSelectWorkflow,
}: {
  item: ApprovalItem;
  onDecided: () => void;
  onSelectWorkflow: (workflowId: string) => void;
}) {
  const [comment, setComment] = useState("");
  const [submitting, setSubmitting] = useState<"approve" | "reject" | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const handleDecision = async (approved: boolean) => {
    setSubmitting(approved ? "approve" : "reject");
    setErr(null);
    try {
      await decideApproval(item.id, approved, comment);
      onDecided();
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSubmitting(null);
    }
  };

  return (
    <div className="rounded-xl border border-amber-500/35 bg-amber-950/20 p-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldAlert className="h-4 w-4 text-amber-400" />
          <span className="font-mono text-xs font-semibold text-amber-200">
            {item.node_id || item.task_id.slice(0, 8)}
          </span>
          {item.workflow_id && (
            <button
              type="button"
              onClick={() => onSelectWorkflow(item.workflow_id!)}
              className="rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[10px] text-amber-300 hover:bg-amber-500/20"
            >
              wf:{item.workflow_id.slice(0, 8)}
            </button>
          )}
        </div>
        <span className="font-mono text-[10px] text-slate-400">{item.created_at}</span>
      </div>

      {item.reason && (
        <p className="mt-2 text-xs font-medium text-amber-100">{item.reason}</p>
      )}
      <p className="mt-1.5 line-clamp-3 rounded bg-slate-950/70 p-2 font-mono text-[11px] text-slate-300">
        {item.question}
      </p>

      <div className="mt-3 flex flex-col gap-2 sm:flex-row">
        <input
          type="text"
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          placeholder="输入审批意见或修改要求（批准后会注入 Agent 上下文）..."
          className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-amber-400 focus:outline-none"
        />
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={submitting !== null}
            onClick={() => handleDecision(true)}
            className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-emerald-500 disabled:opacity-50"
          >
            <Check className="h-3.5 w-3.5" />
            {submitting === "approve" ? "批准中..." : "批准执行"}
          </button>
          <button
            type="button"
            disabled={submitting !== null}
            onClick={() => handleDecision(false)}
            className="inline-flex items-center gap-1 rounded-lg border border-rose-500/40 bg-rose-500/15 px-3 py-1.5 text-xs font-medium text-rose-200 transition hover:bg-rose-500/25 disabled:opacity-50"
          >
            <X className="h-3.5 w-3.5" />
            {submitting === "reject" ? "拒绝中..." : "拒绝并终止"}
          </button>
        </div>
      </div>

      {err && <p className="mt-2 text-xs text-rose-300">{err}</p>}
    </div>
  );
}

export function ApprovalPanel({
  approvals,
  activeWorkflowId,
  onDecided,
  onSelectWorkflow,
}: ApprovalPanelProps) {
  const sorted = [...approvals].sort((a, b) => {
    const aMatch = a.workflow_id === activeWorkflowId ? 0 : 1;
    const bMatch = b.workflow_id === activeWorkflowId ? 0 : 1;
    return aMatch - bMatch;
  });

  if (sorted.length === 0) {
    return (
      <div className="flex h-full flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/50 p-8 text-center text-sm text-slate-400">
        <ShieldAlert className="mb-2 h-8 w-8 text-slate-700" />
        <p className="font-medium text-slate-300">当前没有待审批节点</p>
        <p className="mt-1 text-xs text-slate-500">
          当 Planner 标记高危动作（requires_approval）或 Agent 动态调用 request_human_approval 时，审批卡片会实时出现在这里。
        </p>
      </div>
    );
  }

  return (
    <div className="h-full space-y-3 overflow-y-auto pr-1">
      {sorted.map((item) => (
        <ApprovalCard
          key={item.id}
          item={item}
          onDecided={onDecided}
          onSelectWorkflow={onSelectWorkflow}
        />
      ))}
    </div>
  );
}
