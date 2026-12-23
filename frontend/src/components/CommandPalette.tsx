import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Activity,
  CornerDownLeft,
  Database,
  FileText,
  GitBranch,
  Layers,
  Moon,
  Plus,
  Search,
  ShieldAlert,
  Sparkles,
  Sun,
} from "lucide-react";
import type { WorkflowSummary } from "../types/api";
import type { ThemeMode } from "../utils/theme";
import { StatusBadge } from "./StatusBadge";

interface CommandItem {
  id: string;
  group: string;
  label: string;
  subtitle?: string;
  icon: ReactNode;
  trailing?: ReactNode;
  keywords?: string;
  onSelect: () => void;
}

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  workflows: WorkflowSummary[];
  dagNodes: Array<{ id: string; description: string }>;
  theme: ThemeMode;
  approvalsCount: number;
  onToggleTheme: () => void;
  onNewWorkflow: () => void;
  onSelectTab: (tab: "dag" | "artifacts" | "trace" | "approvals" | "memory" | "output") => void;
  onSelectWorkflow: (workflowId: string) => void;
  onSelectNode: (nodeId: string) => void;
  onSeedDemo: () => void;
}

export function CommandPalette({
  open,
  onClose,
  workflows,
  dagNodes,
  theme,
  approvalsCount,
  onToggleTheme,
  onNewWorkflow,
  onSelectTab,
  onSelectWorkflow,
  onSelectNode,
  onSeedDemo,
}: CommandPaletteProps) {
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActiveIndex(0);
    window.setTimeout(() => inputRef.current?.focus(), 10);
  }, [open]);

  const items = useMemo<CommandItem[]>(() => {
    const actions: CommandItem[] = [
      {
        id: "act-new",
        group: "快捷操作",
        label: "新建 Workflow",
        subtitle: "打开双栏模板向导，启动投放或通用任务",
        icon: <Plus className="h-4 w-4" />,
        keywords: "new create workflow 新建 创建",
        onSelect: onNewWorkflow,
      },
      {
        id: "act-theme",
        group: "快捷操作",
        label: theme === "dark" ? "切换到暖白亮色主题" : "切换到暖炭黑深色主题",
        subtitle: "随时在 Studio Dark 与 Rag Paper Light 间切换",
        icon: theme === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />,
        keywords: "theme dark light 主题 深色 亮色",
        onSelect: onToggleTheme,
      },
      {
        id: "act-seed",
        group: "快捷操作",
        label: "初始化露米演示品牌档案",
        subtitle: "调用 /brands/demo-seed 生成 brand_lumi 资产与禁词",
        icon: <Sparkles className="h-4 w-4" />,
        keywords: "seed demo lumi 演示 初始化 品牌",
        onSelect: onSeedDemo,
      },
      {
        id: "nav-dag",
        group: "视图跳转",
        label: "DAG 拓扑视图",
        icon: <GitBranch className="h-4 w-4" />,
        keywords: "dag graph topology 拓扑",
        onSelect: () => onSelectTab("dag"),
      },
      {
        id: "nav-artifacts",
        group: "视图跳转",
        label: "黑板产物 & 合规预览",
        icon: <Layers className="h-4 w-4" />,
        keywords: "artifacts diff compliance 黑板 产物 合规",
        onSelect: () => onSelectTab("artifacts"),
      },
      {
        id: "nav-trace",
        group: "视图跳转",
        label: "Trace 瀑布流 & 成本分析",
        icon: <Activity className="h-4 w-4" />,
        keywords: "trace cost waterfall 成本 耗时",
        onSelect: () => onSelectTab("trace"),
      },
      {
        id: "nav-approvals",
        group: "视图跳转",
        label: `HITL 人工审批队列 (${approvalsCount})`,
        icon: <ShieldAlert className="h-4 w-4" />,
        keywords: "approval hitl 审批 放行",
        onSelect: () => onSelectTab("approvals"),
      },
      {
        id: "nav-memory",
        group: "视图跳转",
        label: "品牌记忆 & 生效红线规则",
        icon: <Database className="h-4 w-4" />,
        keywords: "memory brand rule 品牌 记忆 规则",
        onSelect: () => onSelectTab("memory"),
      },
      {
        id: "nav-output",
        group: "视图跳转",
        label: "最终产出",
        icon: <FileText className="h-4 w-4" />,
        keywords: "output final 产出 结果",
        onSelect: () => onSelectTab("output"),
      },
    ];

    const nodeItems: CommandItem[] = dagNodes.map((n) => ({
      id: `node-${n.id}`,
      group: "当前 DAG 节点",
      label: n.id,
      subtitle: n.description,
      icon: <GitBranch className="h-3.5 w-3.5" />,
      keywords: `${n.id} ${n.description}`,
      onSelect: () => {
        onSelectTab("dag");
        onSelectNode(n.id);
      },
    }));

    const wfItems: CommandItem[] = workflows.slice(0, 12).map((wf) => ({
      id: `wf-${wf.id}`,
      group: "切换工作流",
      label: wf.goal,
      subtitle: `${wf.domain || "general"}${wf.brand_id ? ` · ${wf.brand_id}` : ""} · ${wf.id.slice(0, 8)}`,
      icon: <FileText className="h-3.5 w-3.5" />,
      trailing: <StatusBadge status={wf.status} compact />,
      keywords: `${wf.goal} ${wf.id} ${wf.brand_id ?? ""} ${wf.domain ?? ""}`,
      onSelect: () => onSelectWorkflow(wf.id),
    }));

    return [...actions, ...nodeItems, ...wfItems];
  }, [
    workflows,
    dagNodes,
    theme,
    approvalsCount,
    onToggleTheme,
    onNewWorkflow,
    onSelectTab,
    onSelectWorkflow,
    onSelectNode,
    onSeedDemo,
  ]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (item) =>
        item.label.toLowerCase().includes(q) ||
        (item.subtitle ?? "").toLowerCase().includes(q) ||
        (item.keywords ?? "").toLowerCase().includes(q) ||
        item.group.toLowerCase().includes(q)
    );
  }, [items, query]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query]);

  if (!open) return null;

  const grouped: Array<{ name: string; items: Array<{ item: CommandItem; flatIndex: number }> }> = [];
  filtered.forEach((item, flatIndex) => {
    let group = grouped.find((g) => g.name === item.group);
    if (!group) {
      group = { name: item.group, items: [] };
      grouped.push(group);
    }
    group.items.push({ item, flatIndex });
  });

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIndex((prev) => (filtered.length > 0 ? (prev + 1) % filtered.length : 0));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIndex((prev) =>
        filtered.length > 0 ? (prev - 1 + filtered.length) % filtered.length : 0
      );
    } else if (e.key === "Enter" && filtered[activeIndex]) {
      e.preventDefault();
      filtered[activeIndex].onSelect();
      onClose();
    } else if (e.key === "Escape") {
      e.preventDefault();
      onClose();
    }
  };

  return (
    <div
      className="fixed inset-0 z-[65] flex items-start justify-center px-4 pt-[12vh]"
      style={{ backgroundColor: "var(--bg-overlay)", backdropFilter: "blur(6px)" }}
      onClick={onClose}
    >
      <div
        className="animate-modal-in w-full max-w-xl overflow-hidden rounded-2xl border"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-default)",
          boxShadow: "var(--shadow-lg)",
        }}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label="命令面板"
      >
        <div
          className="flex items-center gap-3 border-b px-4 py-3"
          style={{ borderColor: "var(--border-subtle)" }}
        >
          <Search className="h-4 w-4 shrink-0" style={{ color: "var(--text-muted)" }} />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="搜索工作流、DAG 节点或执行快捷操作..."
            className="w-full bg-transparent text-sm focus:outline-none"
            style={{ color: "var(--text-primary)" }}
          />
          <kbd
            className="shrink-0 rounded border px-1.5 py-0.5 font-mono text-[10px]"
            style={{
              borderColor: "var(--border-default)",
              color: "var(--text-muted)",
              backgroundColor: "var(--bg-inset)",
            }}
          >
            ESC
          </kbd>
        </div>

        <div className="max-h-[55vh] overflow-y-auto p-2">
          {filtered.length === 0 ? (
            <div className="py-10 text-center text-xs" style={{ color: "var(--text-muted)" }}>
              没有匹配「{query}」的命令或记录
            </div>
          ) : (
            grouped.map((g) => (
              <div key={g.name} className="mb-2 last:mb-0">
                <div
                  className="px-2.5 pb-1 pt-2 text-[10px] font-semibold uppercase tracking-wider"
                  style={{ color: "var(--text-muted)" }}
                >
                  {g.name}
                </div>
                {g.items.map(({ item, flatIndex }) => {
                  const active = flatIndex === activeIndex;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onMouseEnter={() => setActiveIndex(flatIndex)}
                      onClick={() => {
                        item.onSelect();
                        onClose();
                      }}
                      className="flex w-full items-center gap-3 rounded-xl px-2.5 py-2 text-left transition-colors"
                      style={{
                        backgroundColor: active ? "var(--bg-elevated)" : "transparent",
                        color: active ? "var(--text-primary)" : "var(--text-secondary)",
                      }}
                    >
                      <span
                        className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border"
                        style={{
                          backgroundColor: active ? "var(--accent-soft)" : "var(--bg-inset)",
                          borderColor: active ? "var(--accent-border)" : "var(--border-subtle)",
                          color: active ? "var(--accent-text)" : "var(--text-muted)",
                        }}
                      >
                        {item.icon}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-xs font-medium">{item.label}</div>
                        {item.subtitle && (
                          <div
                            className="truncate text-[11px]"
                            style={{ color: "var(--text-muted)" }}
                          >
                            {item.subtitle}
                          </div>
                        )}
                      </div>
                      {item.trailing}
                      {active && (
                        <CornerDownLeft
                          className="h-3.5 w-3.5 shrink-0"
                          style={{ color: "var(--text-muted)" }}
                        />
                      )}
                    </button>
                  );
                })}
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
