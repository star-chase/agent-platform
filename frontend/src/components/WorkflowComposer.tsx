import { useState, type FormEvent } from "react";
import { Loader2, Play, Sparkles, X } from "lucide-react";
import { submitWorkflow } from "../api/client";

interface WorkflowComposerProps {
  open: boolean;
  onClose: () => void;
  onCreated: (workflowId: string) => void;
}

const PRESETS = [
  {
    label: "并行双城对比",
    goal: "分别查询北京和上海的人口，计算两地人口之和与差值，最后撰写一段简明对比报告。",
    budget: "0.05",
  },
  {
    label: "HITL 高危审批流",
    goal: "调研 Python 和 Agent 的核心定位，整理一份简报，最后对外发布到公司全员邮件组。",
    budget: "0.08",
  },
  {
    label: "极低预算闸门测试",
    goal: "分别调研北京、上海、Python、Agent 四个主题并输出综合分析报告。",
    budget: "0.0005",
  },
];

export function WorkflowComposer({ open, onClose, onCreated }: WorkflowComposerProps) {
  const [goal, setGoal] = useState(PRESETS[0].goal);
  const [budget, setBudget] = useState(PRESETS[0].budget);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const trimmed = goal.trim();
    if (!trimmed) {
      setError("请输入任务目标");
      return;
    }
    let parsedBudget: number | null = null;
    if (budget.trim()) {
      const n = Number(budget.trim());
      if (Number.isNaN(n) || n < 0) {
        setError("预算必须是非负数字（留空表示不设上限）");
        return;
      }
      parsedBudget = n;
    }

    setSubmitting(true);
    setError(null);
    try {
      const res = await submitWorkflow(trimmed, parsedBudget);
      onCreated(res.workflow_id);
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm">
      <div className="w-full max-w-xl rounded-2xl border border-slate-800 bg-slate-900 shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-indigo-400" />
            <h2 className="text-sm font-semibold text-slate-100">提交 Multi-Agent Workflow</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4 p-5">
          <div>
            <div className="mb-1.5 flex items-center justify-between text-xs text-slate-400">
              <span>快速预设</span>
              <span className="text-[11px] text-slate-500">提交后会先由 Planner 生成 DAG</span>
            </div>
            <div className="flex flex-wrap gap-2">
              {PRESETS.map((p) => (
                <button
                  key={p.label}
                  type="button"
                  onClick={() => {
                    setGoal(p.goal);
                    setBudget(p.budget);
                  }}
                  className="rounded-lg border border-slate-700/80 bg-slate-800/70 px-2.5 py-1 text-xs text-slate-200 transition hover:border-indigo-400/60 hover:bg-indigo-500/15"
                >
                  {p.label}
                </button>
              ))}
            </div>
          </div>

          <div>
            <label className="mb-1.5 block text-xs font-medium text-slate-300">
              任务目标（Goal）
            </label>
            <textarea
              rows={4}
              value={goal}
              onChange={(e) => setGoal(e.target.value)}
              placeholder="描述复杂目标，Planner 会自动拆解成带依赖关系的 DAG 并派发给不同角色 Worker..."
              className="w-full rounded-xl border border-slate-700 bg-slate-950 p-3 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-400 focus:outline-none"
            />
          </div>

          <div>
            <label className="mb-1.5 block text-xs font-medium text-slate-300">
              总预算上限 USD（可选，90% 处触发预算闸门）
            </label>
            <input
              type="text"
              value={budget}
              onChange={(e) => setBudget(e.target.value)}
              placeholder="例如 0.05（留空表示不限量）"
              className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-400 focus:outline-none"
            />
          </div>

          {error && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              {error}
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-700 px-3.5 py-2 text-xs font-medium text-slate-300 hover:bg-slate-800"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-indigo-500 disabled:opacity-50"
            >
              {submitting ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Planner 规划中...
                </>
              ) : (
                <>
                  <Play className="h-3.5 w-3.5" />
                  提交并规划 DAG
                </>
              )}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
