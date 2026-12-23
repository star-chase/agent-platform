import { useState } from "react";
import { Check, CheckCircle2, ShieldAlert, X } from "lucide-react";
import { decideApproval } from "../api/client";
import type { ApprovalItem } from "../types/api";
import { useToast } from "./Toast";

interface ApprovalPanelProps {
  approvals: ApprovalItem[];
  activeWorkflowId: string | null;
  onDecided: () => void;
  onSelectWorkflow: (workflowId: string) => void;
}

const QUICK_COMMENTS = [
  "合规与预算已复核，准予执行",
  "文案表述可接受，注意控制投放节奏",
  "请补充检测报告编号后重新提交",
];

function ApprovalCard({
  item,
  highlighted,
  onDecided,
  onSelectWorkflow,
}: {
  item: ApprovalItem;
  highlighted: boolean;
  onDecided: () => void;
  onSelectWorkflow: (workflowId: string) => void;
}) {
  const toast = useToast();
  const [comment, setComment] = useState("");
  const [submitting, setSubmitting] = useState<"approve" | "reject" | null>(null);
  const [confirmReject, setConfirmReject] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const handleDecision = async (approved: boolean) => {
    setSubmitting(approved ? "approve" : "reject");
    setErr(null);
    try {
      await decideApproval(item.id, approved, comment);
      toast.push(
        approved
          ? `已批准节点 ${item.node_id || item.task_id.slice(0, 8)} 继续执行`
          : `已拒绝并终止节点 ${item.node_id || item.task_id.slice(0, 8)}`,
        approved ? "success" : "warning"
      );
      onDecided();
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e);
      setErr(msg);
      toast.push(msg, "error");
    } finally {
      setSubmitting(null);
      setConfirmReject(false);
    }
  };

  return (
    <article
      className="animate-fade-up rounded-2xl border p-4 transition-shadow hover:shadow-md"
      style={{
        backgroundColor: "var(--bg-surface)",
        borderColor: highlighted ? "var(--warn-border)" : "var(--border-default)",
        boxShadow: highlighted ? "0 0 0 1px var(--warn-soft), var(--shadow-sm)" : "var(--shadow-sm)",
      }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span
            className="flex h-7 w-7 items-center justify-center rounded-lg border"
            style={{
              backgroundColor: "var(--warn-soft)",
              borderColor: "var(--warn-border)",
              color: "var(--warn-text)",
            }}
          >
            <ShieldAlert className="h-4 w-4" />
          </span>
          <div>
            <div className="flex items-center gap-2">
              <span
                className="font-mono text-xs font-semibold"
                style={{ color: "var(--text-primary)" }}
              >
                {item.node_id || item.task_id.slice(0, 8)}
              </span>
              {highlighted && (
                <span
                  className="rounded-full px-2 py-0.5 text-[10px] font-medium"
                  style={{ backgroundColor: "var(--warn-soft)", color: "var(--warn-text)" }}
                >
                  当前工作流
                </span>
              )}
            </div>
            {item.workflow_id && (
              <button
                type="button"
                onClick={() => onSelectWorkflow(item.workflow_id!)}
                className="font-mono text-[10px] underline decoration-dotted underline-offset-2"
                style={{ color: "var(--accent-text)" }}
              >
                跳转到 {item.workflow_id.length > 14 ? `${item.workflow_id.slice(0, 12)}…` : item.workflow_id}
              </button>
            )}
          </div>
        </div>
        <span className="num-tabular font-mono text-[10px]" style={{ color: "var(--text-muted)" }}>
          {item.created_at}
        </span>
      </div>

      {item.reason && (
        <p className="mt-3 text-xs font-semibold" style={{ color: "var(--warn-text)" }}>
          {item.reason}
        </p>
      )}
      <pre
        className="surface-inset mt-2 max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-xl p-3 font-mono text-[11px] leading-relaxed"
        style={{ color: "var(--text-secondary)" }}
      >
        {item.question}
      </pre>

      {/* Quick comment chips */}
      <div className="mt-3 flex flex-wrap gap-1.5">
        {QUICK_COMMENTS.map((preset) => (
          <button
            key={preset}
            type="button"
            onClick={() => setComment(preset)}
            className="btn-secondary rounded-full px-2.5 py-0.5 text-[10px]"
          >
            + {preset}
          </button>
        ))}
      </div>

      <div className="mt-3 flex flex-col gap-2 sm:flex-row">
        <input
          type="text"
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          placeholder="输入审批意见（批准后会注入 Agent 上下文，驳回会沉淀教训）..."
          className="input-field flex-1 rounded-xl px-3 py-2 text-xs"
        />
        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            disabled={submitting !== null}
            onClick={() => void handleDecision(true)}
            className="btn-primary inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-semibold"
          >
            <Check className="h-3.5 w-3.5" />
            {submitting === "approve" ? "批准中..." : "批准执行"}
          </button>

          {confirmReject ? (
            <div className="flex items-center gap-1">
              <button
                type="button"
                disabled={submitting !== null}
                onClick={() => void handleDecision(false)}
                className="inline-flex items-center gap-1 rounded-xl border px-3 py-2 text-xs font-semibold disabled:opacity-50"
                style={{
                  backgroundColor: "var(--danger)",
                  borderColor: "var(--danger)",
                  color: "#fff",
                }}
              >
                {submitting === "reject" ? "终止中..." : "确认终止"}
              </button>
              <button
                type="button"
                onClick={() => setConfirmReject(false)}
                className="btn-ghost rounded-lg px-2 py-2 text-xs"
              >
                取消
              </button>
            </div>
          ) : (
            <button
              type="button"
              disabled={submitting !== null}
              onClick={() => setConfirmReject(true)}
              className="inline-flex items-center gap-1 rounded-xl border px-3 py-2 text-xs font-medium transition-colors disabled:opacity-50"
              style={{
                backgroundColor: "var(--danger-soft)",
                borderColor: "var(--danger-border)",
                color: "var(--danger-text)",
              }}
            >
              <X className="h-3.5 w-3.5" />
              拒绝并终止
            </button>
          )}
        </div>
      </div>

      {err && (
        <p className="mt-2 text-xs" style={{ color: "var(--danger-text)" }}>
          {err}
        </p>
      )}
    </article>
  );
}

export function ApprovalPanel({
  approvals,
  activeWorkflowId,
  onDecided,
  onSelectWorkflow,
}: ApprovalPanelProps) {
  const currentApprovals = approvals.filter((a) => a.workflow_id === activeWorkflowId);
  const otherApprovals = approvals.filter((a) => a.workflow_id !== activeWorkflowId);

  if (approvals.length === 0) {
    return (
      <div
        className="surface-card flex h-full flex-col items-center justify-center rounded-2xl border-dashed p-10 text-center"
        style={{ borderColor: "var(--border-default)", color: "var(--text-muted)" }}
      >
        <CheckCircle2 className="mb-3 h-8 w-8" style={{ color: "var(--success)", opacity: 0.65 }} />
        <p className="text-sm font-medium" style={{ color: "var(--text-secondary)" }}>
          所有审批门控均已清零
        </p>
        <p className="mt-1 max-w-sm text-xs leading-relaxed">
          当节点命中静态审批门控（如投放发布）或引擎策略拦截时，待签批卡片会实时推入这里。
        </p>
      </div>
    );
  }

  return (
    <div className="h-full space-y-5 overflow-y-auto pr-1">
      {currentApprovals.length > 0 && (
        <section className="space-y-2.5">
          <div
            className="text-[11px] font-semibold uppercase tracking-wider"
            style={{ color: "var(--warn-text)" }}
          >
            当前工作流待审批 ({currentApprovals.length})
          </div>
          {currentApprovals.map((item) => (
            <ApprovalCard
              key={item.id}
              item={item}
              highlighted
              onDecided={onDecided}
              onSelectWorkflow={onSelectWorkflow}
            />
          ))}
        </section>
      )}

      {otherApprovals.length > 0 && (
        <section className="space-y-2.5">
          <div
            className="text-[11px] font-semibold uppercase tracking-wider"
            style={{ color: "var(--text-muted)" }}
          >
            其他工作流待审批 ({otherApprovals.length})
          </div>
          {otherApprovals.map((item) => (
            <ApprovalCard
              key={item.id}
              item={item}
              highlighted={false}
              onDecided={onDecided}
              onSelectWorkflow={onSelectWorkflow}
            />
          ))}
        </section>
      )}
    </div>
  );
}
