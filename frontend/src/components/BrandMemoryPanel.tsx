import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import {
  Archive,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  Database,
  History,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  Shield,
  Sparkles,
} from "lucide-react";
import {
  archiveMemory,
  listBrandEpisodic,
  listBrandMemories,
  listComplianceRules,
  promoteMemory,
  putBrandMemory,
  seedDemoBrandLumi,
} from "../api/client";
import type {
  BrandMemoryRecord,
  BrandSummaryItem,
  ComplianceRuleRecord,
  EpisodicMemoryRecord,
} from "../types/api";
import { CopyButton } from "./CopyButton";
import { useToast } from "./Toast";

interface BrandMemoryPanelProps {
  brands: BrandSummaryItem[];
  initialBrandId?: string | null;
  onBrandsChanged: () => void;
}

const CATEGORY_LABELS: Record<string, string> = {
  tone: "品牌调性",
  claim_evidence: "获批功效资质",
  forbidden_phrase: "品牌禁用词",
  selling_point: "核心卖点",
  audience: "目标受众",
  channel_pref: "渠道偏好",
  product_spec: "产品简报",
  brand_guideline: "品牌规范",
  general: "通用档案",
};

function renderMemoryValue(val: unknown): string {
  if (typeof val === "string") return val;
  if (val && typeof val === "object") {
    const obj = val as Record<string, unknown>;
    if (typeof obj.phrase === "string") {
      return obj.reason ? `「${obj.phrase}」— ${String(obj.reason)}` : `「${obj.phrase}」`;
    }
    if (typeof obj.claim === "string") {
      return `${obj.report_id ? `[${String(obj.report_id)}] ` : ""}${obj.claim}`;
    }
    return JSON.stringify(val, null, 2);
  }
  return String(val ?? "");
}

export function BrandMemoryPanel({
  brands,
  initialBrandId,
  onBrandsChanged,
}: BrandMemoryPanelProps) {
  const toast = useToast();
  const [brandId, setBrandId] = useState<string>(initialBrandId || brands[0]?.brand_id || "brand_lumi");
  const [memories, setMemories] = useState<BrandMemoryRecord[]>([]);
  const [episodic, setEpisodic] = useState<EpisodicMemoryRecord[]>([]);
  const [rules, setRules] = useState<ComplianceRuleRecord[]>([]);
  const [section, setSection] = useState<"l3" | "l4" | "rules">("l3");
  const [query, setQuery] = useState("");
  const [ruleSeverity, setRuleSeverity] = useState<"all" | "high" | "medium">("all");
  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [showHistory, setShowHistory] = useState(false);

  const [loading, setLoading] = useState(false);
  const [seeding, setSeeding] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Create L3 form
  const [newCategory, setNewCategory] = useState("forbidden_phrase");
  const [newKey, setNewKey] = useState("");
  const [newValue, setNewValue] = useState("");
  const [newStatus, setNewStatus] = useState<"ACTIVE" | "CANDIDATE">("ACTIVE");
  const [creating, setCreating] = useState(false);

  useEffect(() => {
    if (initialBrandId && initialBrandId.trim()) {
      setBrandId(initialBrandId.trim());
    } else if (brands.length > 0 && !brandId) {
      setBrandId(brands[0].brand_id);
    }
  }, [initialBrandId, brands, brandId]);

  const loadData = useCallback(async (targetBrand: string) => {
    const bid = targetBrand.trim();
    if (!bid) return;
    setLoading(true);
    setError(null);
    try {
      const [mems, eps, rls] = await Promise.all([
        listBrandMemories(bid, "ALL"),
        listBrandEpisodic(bid, "", 20),
        listComplianceRules(bid),
      ]);
      setMemories(mems);
      setEpisodic(eps);
      setRules(rls);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (brandId.trim()) {
      void loadData(brandId);
    }
  }, [brandId, loadData]);

  const q = query.trim().toLowerCase();

  const candidateMemories = useMemo(
    () => memories.filter((m) => m.status === "CANDIDATE"),
    [memories]
  );

  const activeMemories = useMemo(
    () =>
      memories.filter((m) => {
        if (m.status !== "ACTIVE") return false;
        if (categoryFilter !== "all" && m.category !== categoryFilter) return false;
        if (!q) return true;
        return (
          m.memory_key.toLowerCase().includes(q) ||
          m.category.toLowerCase().includes(q) ||
          renderMemoryValue(m.value).toLowerCase().includes(q)
        );
      }),
    [memories, categoryFilter, q]
  );

  const totalActiveCount = useMemo(
    () => memories.filter((m) => m.status === "ACTIVE").length,
    [memories]
  );

  const historyMemories = useMemo(
    () => memories.filter((m) => m.status === "SUPERSEDED" || m.status === "ARCHIVED"),
    [memories]
  );

  const filteredEpisodic = useMemo(() => {
    if (!q) return episodic;
    return episodic.filter(
      (ep) =>
        ep.title.toLowerCase().includes(q) ||
        ep.summary.toLowerCase().includes(q) ||
        ep.memory_type.toLowerCase().includes(q) ||
        (ep.channel ?? "").toLowerCase().includes(q)
    );
  }, [episodic, q]);

  const filteredRules = useMemo(
    () =>
      rules.filter((r) => {
        if (ruleSeverity !== "all" && r.severity !== ruleSeverity) return false;
        if (!q) return true;
        return (
          r.rule_code.toLowerCase().includes(q) ||
          r.description.toLowerCase().includes(q) ||
          r.pattern.toLowerCase().includes(q) ||
          r.scope.toLowerCase().includes(q)
        );
      }),
    [rules, ruleSeverity, q]
  );

  const handleSeedDemo = async () => {
    setSeeding(true);
    setError(null);
    try {
      await seedDemoBrandLumi();
      setBrandId("brand_lumi");
      onBrandsChanged();
      await loadData("brand_lumi");
      toast.push("已初始化露米 (brand_lumi) 演示品牌档案与禁词规则", "success");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(msg);
      toast.push(msg, "error");
    } finally {
      setSeeding(false);
    }
  };

  const handlePromote = async (id: string) => {
    setBusyId(id);
    setError(null);
    try {
      await promoteMemory("brand_memories", id);
      onBrandsChanged();
      await loadData(brandId);
      toast.push("已晋升为 ACTIVE 生效资产", "success");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(msg);
      toast.push(msg, "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleArchive = async (
    table: "brand_memories" | "episodic_memories",
    id: string
  ) => {
    setBusyId(id);
    setError(null);
    try {
      await archiveMemory(table, id);
      onBrandsChanged();
      await loadData(brandId);
      toast.push("已归档（保留审计留痕）", "info");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(msg);
      toast.push(msg, "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleCreateMemory = async (e: FormEvent) => {
    e.preventDefault();
    const bid = brandId.trim();
    if (!bid || !newKey.trim() || !newValue.trim()) {
      setError("请填写品牌 ID、键名与内容");
      return;
    }
    setCreating(true);
    setError(null);
    try {
      let parsedValue: unknown = newValue.trim();
      if (newCategory === "forbidden_phrase") {
        parsedValue = { phrase: newValue.trim() };
      } else if (newCategory === "claim_evidence") {
        parsedValue = { report_id: newKey.trim(), claim: newValue.trim() };
      } else if (newValue.trim().startsWith("{")) {
        try {
          parsedValue = JSON.parse(newValue.trim());
        } catch {
          parsedValue = newValue.trim();
        }
      }
      await putBrandMemory(bid, {
        category: newCategory,
        memory_key: newKey.trim(),
        value: parsedValue,
        status: newStatus,
        source: "workbench_manual",
      });
      setNewKey("");
      setNewValue("");
      setShowCreateForm(false);
      onBrandsChanged();
      await loadData(bid);
      toast.push(`已写入 ${newStatus} 品牌资产`, "success");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(msg);
      toast.push(msg, "error");
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="flex h-full flex-col gap-3 overflow-hidden">
      {/* Header toolbar */}
      <div className="surface-card space-y-3 rounded-2xl p-4">
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <Database className="h-4 w-4" style={{ color: "var(--accent-text)" }} />
            <span className="text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
              品牌隔离空间
            </span>
            <input
              type="text"
              list="memory-panel-brands"
              value={brandId}
              onChange={(e) => setBrandId(e.target.value)}
              placeholder="输入 brand_id"
              className="input-field w-40 rounded-lg px-2.5 py-1 font-mono text-xs"
            />
            <datalist id="memory-panel-brands">
              {brands.map((b) => (
                <option key={b.brand_id} value={b.brand_id} />
              ))}
            </datalist>
            <button
              type="button"
              onClick={() => void loadData(brandId)}
              className="btn-secondary rounded-lg p-1.5"
              title="刷新记忆"
              aria-label="刷新记忆"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={seeding}
              onClick={() => void handleSeedDemo()}
              className="btn-secondary inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium"
              style={{
                borderColor: "var(--accent-border)",
                color: "var(--accent-text)",
              }}
            >
              {seeding ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Sparkles className="h-3.5 w-3.5" />
              )}
              初始化露米演示档案
            </button>
            {section === "l3" && (
              <button
                type="button"
                onClick={() => setShowCreateForm((v) => !v)}
                className="btn-primary inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-semibold"
              >
                <Plus className="h-3.5 w-3.5" />
                {showCreateForm ? "收起表单" : "新增资产"}
              </button>
            )}
          </div>
        </div>

        {/* Known brands quick switcher + search + section tabs */}
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap items-center gap-1.5">
            {brands.map((b) => {
              const active = b.brand_id === brandId;
              return (
                <button
                  key={b.brand_id}
                  type="button"
                  onClick={() => setBrandId(b.brand_id)}
                  className="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[11px] transition-colors"
                  style={{
                    backgroundColor: active ? "var(--accent-soft)" : "var(--bg-inset)",
                    borderColor: active ? "var(--accent-border)" : "var(--border-subtle)",
                    color: active ? "var(--accent-text)" : "var(--text-secondary)",
                  }}
                >
                  {b.brand_id}
                  {b.candidate_memories > 0 && (
                    <span
                      className="num-tabular rounded-full px-1.5 text-[10px] font-semibold"
                      style={{ backgroundColor: "var(--warn-soft)", color: "var(--warn-text)" }}
                    >
                      {b.candidate_memories}
                    </span>
                  )}
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search
                className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2"
                style={{ color: "var(--text-muted)" }}
              />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="筛选键名、描述或规则..."
                className="input-field w-48 rounded-lg py-1 pl-8 pr-2.5 text-xs"
              />
            </div>

            <div className="surface-inset inline-flex rounded-xl p-0.5 text-xs">
              {[
                { id: "l3" as const, label: `L3 档案 (${totalActiveCount})` },
                { id: "l4" as const, label: `L4 复盘 (${episodic.length})` },
                { id: "rules" as const, label: `红线规则 (${rules.length})` },
              ].map((item) => (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setSection(item.id)}
                  className="num-tabular rounded-lg px-2.5 py-1 font-medium transition-colors"
                  style={{
                    backgroundColor: section === item.id ? "var(--bg-elevated)" : "transparent",
                    color: section === item.id ? "var(--text-primary)" : "var(--text-muted)",
                  }}
                >
                  {item.label}
                </button>
              ))}
            </div>
          </div>
        </div>
      </div>

      {error && (
        <div
          className="rounded-xl border px-3.5 py-2 text-xs"
          style={{
            backgroundColor: "var(--danger-soft)",
            borderColor: "var(--danger-border)",
            color: "var(--danger-text)",
          }}
        >
          {error}
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-y-auto pr-1">
        {section === "l3" && (
          <div className="space-y-4">
            {/* Write-Gate review queue */}
            {candidateMemories.length > 0 && (
              <div
                className="animate-fade-up rounded-2xl border p-4"
                style={{
                  backgroundColor: "var(--warn-soft)",
                  borderColor: "var(--warn-border)",
                }}
              >
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-xs font-semibold" style={{ color: "var(--warn-text)" }}>
                    待审写入门控队列 · {candidateMemories.length} 条（CANDIDATE → ACTIVE）
                  </h3>
                  <span className="text-[11px]" style={{ color: "var(--text-secondary)" }}>
                    确认前不会注入提示词，防止误判污染规则
                  </span>
                </div>
                <div className="space-y-2">
                  {candidateMemories.map((m) => (
                    <div
                      key={m.id}
                      className="surface-card flex flex-wrap items-center justify-between gap-3 rounded-xl px-3.5 py-2.5 text-xs"
                    >
                      <div className="min-w-0 flex-1 space-y-0.5">
                        <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                          <span className="font-semibold" style={{ color: "var(--warn-text)" }}>
                            {CATEGORY_LABELS[m.category] || m.category}
                          </span>
                          <span style={{ color: "var(--text-primary)" }}>{m.memory_key}</span>
                          {m.source && (
                            <span style={{ color: "var(--text-muted)" }}>· {m.source}</span>
                          )}
                        </div>
                        <p style={{ color: "var(--text-secondary)" }}>
                          {renderMemoryValue(m.value)}
                        </p>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          disabled={busyId === m.id}
                          onClick={() => void handlePromote(m.id)}
                          className="btn-primary inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs font-semibold"
                        >
                          <Check className="h-3.5 w-3.5" />
                          确认生效
                        </button>
                        <button
                          type="button"
                          disabled={busyId === m.id}
                          onClick={() => void handleArchive("brand_memories", m.id)}
                          className="btn-secondary inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs"
                        >
                          <Archive className="h-3.5 w-3.5" />
                          归档
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Collapsible create form */}
            {showCreateForm && (
              <form
                onSubmit={(e) => void handleCreateMemory(e)}
                className="surface-card animate-fade-up grid grid-cols-1 gap-2.5 rounded-2xl p-4 md:grid-cols-12"
              >
                <select
                  value={newCategory}
                  onChange={(e) => setNewCategory(e.target.value)}
                  className="input-field rounded-xl px-2.5 py-2 text-xs md:col-span-3"
                >
                  {Object.entries(CATEGORY_LABELS).map(([k, label]) => (
                    <option key={k} value={k}>
                      {label} ({k})
                    </option>
                  ))}
                </select>
                <input
                  type="text"
                  value={newKey}
                  onChange={(e) => setNewKey(e.target.value)}
                  placeholder="键名（如 CERT-2026-099）"
                  className="input-field rounded-xl px-3 py-2 font-mono text-xs md:col-span-3"
                />
                <input
                  type="text"
                  value={newValue}
                  onChange={(e) => setNewValue(e.target.value)}
                  placeholder="内容（禁用词原词 / 获批宣称 / 品牌调性）"
                  className="input-field rounded-xl px-3 py-2 text-xs md:col-span-3"
                />
                <select
                  value={newStatus}
                  onChange={(e) => setNewStatus(e.target.value as "ACTIVE" | "CANDIDATE")}
                  className="input-field rounded-xl px-2 py-2 font-mono text-xs md:col-span-2"
                >
                  <option value="ACTIVE">ACTIVE 生效</option>
                  <option value="CANDIDATE">CAND 待审</option>
                </select>
                <button
                  type="submit"
                  disabled={creating}
                  className="btn-primary inline-flex items-center justify-center gap-1 rounded-xl px-3 py-2 text-xs font-semibold md:col-span-1"
                >
                  {creating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : "写入"}
                </button>
              </form>
            )}

            {/* Category filter chips */}
            {totalActiveCount > 0 && (
              <div className="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  onClick={() => setCategoryFilter("all")}
                  className="rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors"
                  style={{
                    backgroundColor: categoryFilter === "all" ? "var(--accent-soft)" : "var(--bg-surface)",
                    borderColor: categoryFilter === "all" ? "var(--accent-border)" : "var(--border-subtle)",
                    color: categoryFilter === "all" ? "var(--accent-text)" : "var(--text-secondary)",
                  }}
                >
                  全部类别
                </button>
                {Array.from(
                  new Set(memories.filter((m) => m.status === "ACTIVE").map((m) => m.category))
                ).map((cat) => {
                  const active = categoryFilter === cat;
                  return (
                    <button
                      key={cat}
                      type="button"
                      onClick={() => setCategoryFilter(cat)}
                      className="rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors"
                      style={{
                        backgroundColor: active ? "var(--accent-soft)" : "var(--bg-surface)",
                        borderColor: active ? "var(--accent-border)" : "var(--border-subtle)",
                        color: active ? "var(--accent-text)" : "var(--text-secondary)",
                      }}
                    >
                      {CATEGORY_LABELS[cat] || cat}
                    </button>
                  );
                })}
              </div>
            )}

            {/* Active memories */}
            <div className="surface-card rounded-2xl p-4">
              <div className="mb-3 flex items-center gap-2 text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
                <BookOpen className="h-4 w-4" style={{ color: "var(--success)" }} />
                生效中的品牌资产（ACTIVE）
              </div>
              {activeMemories.length === 0 ? (
                <p className="py-8 text-center text-xs" style={{ color: "var(--text-muted)" }}>
                  {totalActiveCount === 0
                    ? `品牌「${brandId}」暂无生效档案；可点击右上角「初始化露米演示档案」或「新增资产」。`
                    : "当前筛选条件下无匹配资产。"}
                </p>
              ) : (
                <div className="divider-list" style={{ borderColor: "var(--border-subtle)" }}>
                  {activeMemories.map((m) => {
                    const rendered = renderMemoryValue(m.value);
                    return (
                      <div
                        key={m.id}
                        className="flex items-start justify-between gap-3 py-3 text-xs first:pt-0 last:pb-0"
                      >
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                            <span
                              className="rounded px-1.5 py-0.5 font-sans text-[10px] font-semibold"
                              style={{
                                backgroundColor: "var(--accent-soft)",
                                color: "var(--accent-text)",
                              }}
                            >
                              {CATEGORY_LABELS[m.category] || m.category}
                            </span>
                            <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                              {m.memory_key}
                            </span>
                            <span style={{ color: "var(--text-faint)" }}>{m.updated_at}</span>
                          </div>
                          <p
                            className="whitespace-pre-wrap break-words leading-relaxed"
                            style={{ color: "var(--text-secondary)" }}
                          >
                            {rendered}
                          </p>
                        </div>
                        <div className="flex shrink-0 items-center gap-1">
                          <CopyButton text={rendered} toastMessage="已复制资产内容" compact />
                          <button
                            type="button"
                            disabled={busyId === m.id}
                            onClick={() => void handleArchive("brand_memories", m.id)}
                            className="btn-ghost rounded-md p-1.5"
                            title="归档遗忘（保留审计记录）"
                          >
                            <Archive className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              {historyMemories.length > 0 && (
                <div
                  className="mt-4 border-t pt-3"
                  style={{ borderColor: "var(--border-subtle)" }}
                >
                  <button
                    type="button"
                    onClick={() => setShowHistory((v) => !v)}
                    className="btn-ghost inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-[11px] font-medium"
                  >
                    {showHistory ? (
                      <ChevronDown className="h-3.5 w-3.5" />
                    ) : (
                      <ChevronRight className="h-3.5 w-3.5" />
                    )}
                    历史审计记录（{historyMemories.length} 条 SUPERSEDED / ARCHIVED）
                  </button>
                  {showHistory && (
                    <div
                      className="mt-2 divider-list rounded-xl border px-3 py-2"
                      style={{
                        backgroundColor: "var(--bg-inset)",
                        borderColor: "var(--border-subtle)",
                      }}
                    >
                      {historyMemories.map((h) => (
                        <div key={h.id} className="py-2 text-[11px]" style={{ color: "var(--text-muted)" }}>
                          <span className="font-mono font-semibold">[{h.status}]</span>{" "}
                          <span className="font-mono">{h.memory_key}</span> — {renderMemoryValue(h.value)}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        )}

        {section === "l4" && (
          <div className="surface-card rounded-2xl p-4">
            <div className="mb-3 flex items-center gap-2 text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
              <History className="h-4 w-4" style={{ color: "var(--info)" }} />
              L4 情景记忆（复盘案例 / 审批教训 / 竞品 TTL 缓存）
            </div>
            {filteredEpisodic.length === 0 ? (
              <p className="py-8 text-center text-xs" style={{ color: "var(--text-muted)" }}>
                暂无匹配的 L4 情景记忆。完成工作流或执行人工审校后会自动沉淀。
              </p>
            ) : (
              <div className="divider-list" style={{ borderColor: "var(--border-subtle)" }}>
                {filteredEpisodic.map((ep) => (
                  <div
                    key={ep.id}
                    className="flex items-start justify-between gap-3 py-3 text-xs first:pt-0"
                  >
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                        <span
                          className="rounded px-1.5 py-0.5 text-[10px] font-semibold"
                          style={{ backgroundColor: "var(--info-soft)", color: "var(--info-text)" }}
                        >
                          {ep.memory_type}
                        </span>
                        {ep.channel && (
                          <span style={{ color: "var(--text-secondary)" }}>#{ep.channel}</span>
                        )}
                        <span style={{ color: "var(--text-faint)" }}>{ep.created_at}</span>
                        {ep.expires_at && (
                          <span style={{ color: "var(--warn-text)" }}>TTL 至 {ep.expires_at}</span>
                        )}
                      </div>
                      <div className="font-semibold" style={{ color: "var(--text-primary)" }}>
                        {ep.title}
                      </div>
                      <p className="leading-relaxed" style={{ color: "var(--text-secondary)" }}>
                        {ep.summary}
                      </p>
                    </div>
                    <button
                      type="button"
                      disabled={busyId === ep.id}
                      onClick={() => void handleArchive("episodic_memories", ep.id)}
                      className="btn-ghost shrink-0 rounded-md p-1.5"
                      title="归档该情景记忆"
                    >
                      <Archive className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {section === "rules" && (
          <div className="surface-card rounded-2xl p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
                <Shield className="h-4 w-4" style={{ color: "var(--danger)" }} />
                生效中的确定性合规规则库（{filteredRules.length}）
              </div>
              <div className="flex gap-1">
                {[
                  { id: "all" as const, label: "全部" },
                  { id: "high" as const, label: "高危" },
                  { id: "medium" as const, label: "中危" },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setRuleSeverity(opt.id)}
                    className="rounded-md border px-2 py-0.5 text-[10px] font-medium transition-colors"
                    style={{
                      backgroundColor: ruleSeverity === opt.id ? "var(--accent-soft)" : "transparent",
                      borderColor: ruleSeverity === opt.id ? "var(--accent-border)" : "var(--border-subtle)",
                      color: ruleSeverity === opt.id ? "var(--accent-text)" : "var(--text-muted)",
                    }}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>
            <div className="divider-list" style={{ borderColor: "var(--border-subtle)" }}>
              {filteredRules.map((r) => {
                const isHigh = r.severity === "high";
                return (
                  <div key={r.id} className="space-y-1 py-3 text-xs first:pt-0">
                    <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                      <span
                        className="rounded px-1.5 py-0.5 text-[10px] font-semibold"
                        style={{
                          backgroundColor: isHigh ? "var(--danger-soft)" : "var(--warn-soft)",
                          color: isHigh ? "var(--danger-text)" : "var(--warn-text)",
                        }}
                      >
                        {r.severity.toUpperCase()}
                      </span>
                      <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                        {r.rule_code}
                      </span>
                      <span style={{ color: "var(--accent-text)" }}>{r.scope}</span>
                    </div>
                    <p style={{ color: "var(--text-secondary)" }}>{r.description}</p>
                    <div className="font-mono text-[11px]" style={{ color: "var(--text-muted)" }}>
                      匹配：{r.pattern}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
