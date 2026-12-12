import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import {
  Archive,
  BookOpen,
  Check,
  Database,
  History,
  Loader2,
  Plus,
  RefreshCw,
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
  const [brandId, setBrandId] = useState<string>(initialBrandId || brands[0]?.brand_id || "brand_lumi");
  const [memories, setMemories] = useState<BrandMemoryRecord[]>([]);
  const [episodic, setEpisodic] = useState<EpisodicMemoryRecord[]>([]);
  const [rules, setRules] = useState<ComplianceRuleRecord[]>([]);
  const [section, setSection] = useState<"l3" | "l4" | "rules">("l3");
  const [loading, setLoading] = useState(false);
  const [seeding, setSeeding] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // 新增 L3 记忆表单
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

  const candidateMemories = useMemo(
    () => memories.filter((m) => m.status === "CANDIDATE"),
    [memories]
  );
  const activeMemories = useMemo(
    () => memories.filter((m) => m.status === "ACTIVE"),
    [memories]
  );
  const historyMemories = useMemo(
    () => memories.filter((m) => m.status === "SUPERSEDED" || m.status === "ARCHIVED"),
    [memories]
  );

  const handleSeedDemo = async () => {
    setSeeding(true);
    setError(null);
    try {
      await seedDemoBrandLumi();
      setBrandId("brand_lumi");
      onBrandsChanged();
      await loadData("brand_lumi");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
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
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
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
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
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
      onBrandsChanged();
      await loadData(bid);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="flex h-full flex-col gap-3 overflow-hidden">
      {/* 品牌选择与子视图切换条 */}
      <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-slate-800 bg-slate-900/70 px-3.5 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <Database className="h-4 w-4 text-indigo-400" />
          <label className="text-xs text-slate-400">品牌隔离空间：</label>
          <input
            type="text"
            list="memory-panel-brands"
            value={brandId}
            onChange={(e) => setBrandId(e.target.value)}
            placeholder="输入 brand_id"
            className="w-40 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 font-mono text-xs text-slate-100 focus:border-indigo-400 focus:outline-none"
          />
          <datalist id="memory-panel-brands">
            {brands.map((b) => (
              <option key={b.brand_id} value={b.brand_id} />
            ))}
          </datalist>
          <button
            type="button"
            onClick={() => void loadData(brandId)}
            className="rounded-lg border border-slate-700 bg-slate-950 p-1.5 text-slate-400 transition-colors hover:text-slate-100"
            title="刷新记忆"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
          <button
            type="button"
            disabled={seeding}
            onClick={handleSeedDemo}
            className="inline-flex items-center gap-1 rounded-lg border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-1 text-xs text-indigo-200 transition-colors hover:bg-indigo-500/20 disabled:opacity-50"
          >
            {seeding ? <Loader2 className="h-3 w-3 animate-spin" /> : <Sparkles className="h-3 w-3" />}
            初始化露米演示档案
          </button>
        </div>

        <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-xs">
          {[
            { id: "l3" as const, label: `L3 品牌档案 (${activeMemories.length} / 待审 ${candidateMemories.length})` },
            { id: "l4" as const, label: `L4 情景复盘 (${episodic.length})` },
            { id: "rules" as const, label: `生效红线规则 (${rules.length})` },
          ].map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setSection(item.id)}
              className={`rounded-md px-2.5 py-1 transition-colors ${
                section === item.id
                  ? "bg-slate-800 text-slate-100"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              {item.label}
            </button>
          ))}
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          {error}
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-y-auto pr-1">
        {section === "l3" && (
          <div className="space-y-4">
            {/* 写入门控队列：CANDIDATE 待人工审核晋升 */}
            {candidateMemories.length > 0 && (
              <div className="rounded-xl border border-amber-500/40 bg-amber-950/15 p-3.5">
                <div className="mb-2.5 flex items-center justify-between">
                  <h3 className="text-xs font-semibold text-amber-200">
                    写入门控审核队列（CANDIDATE → ACTIVE，共 {candidateMemories.length} 条）
                  </h3>
                  <span className="text-[11px] text-amber-300/80">
                    未确认前不生效，杜绝误判污染长期规则
                  </span>
                </div>
                <div className="divide-y divide-amber-500/20">
                  {candidateMemories.map((m) => (
                    <div
                      key={m.id}
                      className="flex flex-wrap items-center justify-between gap-2 py-2.5 first:pt-0 last:pb-0 text-xs"
                    >
                      <div className="min-w-0 flex-1 space-y-0.5">
                        <div className="flex items-center gap-2 font-mono text-[11px]">
                          <span className="text-amber-300">
                            {CATEGORY_LABELS[m.category] || m.category}
                          </span>
                          <span className="text-slate-200">{m.memory_key}</span>
                          {m.source && <span className="text-slate-500">来源: {m.source}</span>}
                        </div>
                        <p className="text-slate-200">{renderMemoryValue(m.value)}</p>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          disabled={busyId === m.id}
                          onClick={() => handlePromote(m.id)}
                          className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-emerald-500 disabled:opacity-50"
                        >
                          <Check className="h-3.5 w-3.5" />
                          确认生效
                        </button>
                        <button
                          type="button"
                          disabled={busyId === m.id}
                          onClick={() => handleArchive("brand_memories", m.id)}
                          className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-slate-300 transition-colors hover:border-rose-500/40 hover:text-rose-200 disabled:opacity-50"
                        >
                          <Archive className="h-3.5 w-3.5" />
                          忽略归档
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* 新增 L3 品牌档案表单 */}
            <form
              onSubmit={handleCreateMemory}
              className="grid grid-cols-1 gap-2 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 md:grid-cols-12"
            >
              <select
                value={newCategory}
                onChange={(e) => setNewCategory(e.target.value)}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 md:col-span-3"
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
                placeholder="键名（如 CERT-2026-099 / no_whitening）"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-500 md:col-span-3"
              />
              <input
                type="text"
                value={newValue}
                onChange={(e) => setNewValue(e.target.value)}
                placeholder="内容（禁用词原词 / 获批功效宣称 / 品牌调性）"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 md:col-span-4"
              />
              <select
                value={newStatus}
                onChange={(e) => setNewStatus(e.target.value as "ACTIVE" | "CANDIDATE")}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 font-mono text-xs text-slate-200 md:col-span-1"
              >
                <option value="ACTIVE">ACTIVE</option>
                <option value="CANDIDATE">CAND</option>
              </select>
              <button
                type="submit"
                disabled={creating}
                className="inline-flex items-center justify-center gap-1 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-indigo-500 disabled:opacity-50 md:col-span-1"
              >
                <Plus className="h-3.5 w-3.5" />
                写入
              </button>
            </form>

            {/* 已生效 L3 资产清单 */}
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              <div className="mb-2 flex items-center gap-2 text-xs font-semibold text-slate-200">
                <BookOpen className="h-4 w-4 text-emerald-400" />
                生效中的品牌资产（ACTIVE，自动注入该品牌所有节点稳定系统前缀）
              </div>
              {activeMemories.length === 0 ? (
                <p className="py-4 text-center text-xs text-slate-500">
                  品牌「{brandId}」暂无已生效档案；可点击上方「初始化露米演示档案」或手动新增。
                </p>
              ) : (
                <div className="divide-y divide-slate-800/80">
                  {activeMemories.map((m) => (
                    <div
                      key={m.id}
                      className="flex items-start justify-between gap-3 py-2.5 text-xs first:pt-0 last:pb-0"
                    >
                      <div className="min-w-0 flex-1 space-y-0.5">
                        <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                          <span className="text-indigo-300">
                            {CATEGORY_LABELS[m.category] || m.category}
                          </span>
                          <span className="font-semibold text-slate-100">{m.memory_key}</span>
                          <span className="text-slate-500">{m.updated_at}</span>
                        </div>
                        <p className="whitespace-pre-wrap break-words text-slate-300">
                          {renderMemoryValue(m.value)}
                        </p>
                      </div>
                      <button
                        type="button"
                        disabled={busyId === m.id}
                        onClick={() => handleArchive("brand_memories", m.id)}
                        className="shrink-0 rounded-md p-1.5 text-slate-500 transition-colors hover:bg-slate-800 hover:text-rose-300"
                        title="归档遗忘（保留审计记录）"
                      >
                        <Archive className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ))}
                </div>
              )}

              {historyMemories.length > 0 && (
                <div className="mt-3 border-t border-slate-800 pt-2.5 text-[11px] text-slate-500">
                  历史审计记录：{historyMemories.length} 条（SUPERSEDED / ARCHIVED）
                </div>
              )}
            </div>
          </div>
        )}

        {section === "l4" && (
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
            <div className="mb-2.5 flex items-center gap-2 text-xs font-semibold text-slate-200">
              <History className="h-4 w-4 text-cyan-400" />
              L4 情景记忆（审批教训 / 历史复盘案例 / 7 天 TTL 竞品情报缓存）
            </div>
            {episodic.length === 0 ? (
              <p className="py-6 text-center text-xs text-slate-500">
                品牌「{brandId}」暂无 L4 情景记忆。完成工作流或执行人工审校后会自动沉淀。
              </p>
            ) : (
              <div className="divide-y divide-slate-800/80">
                {episodic.map((ep) => (
                  <div key={ep.id} className="flex items-start justify-between gap-3 py-3 text-xs first:pt-0">
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                        <span className="text-cyan-300">{ep.memory_type}</span>
                        {ep.channel && <span className="text-slate-400">#{ep.channel}</span>}
                        <span className="text-slate-500">{ep.created_at}</span>
                        {ep.expires_at && (
                          <span className="text-amber-300/80">TTL 至 {ep.expires_at}</span>
                        )}
                      </div>
                      <div className="font-medium text-slate-100">{ep.title}</div>
                      <p className="leading-relaxed text-slate-300">{ep.summary}</p>
                    </div>
                    <button
                      type="button"
                      disabled={busyId === ep.id}
                      onClick={() => handleArchive("episodic_memories", ep.id)}
                      className="shrink-0 rounded-md p-1.5 text-slate-500 transition-colors hover:bg-slate-800 hover:text-rose-300"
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
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
            <div className="mb-2.5 flex items-center gap-2 text-xs font-semibold text-slate-200">
              <Shield className="h-4 w-4 text-rose-400" />
              生效中的确定性合规规则库（广告法全局 + 渠道规则 + 品牌规则）
            </div>
            <div className="divide-y divide-slate-800/80">
              {rules.map((r) => (
                <div key={r.id} className="space-y-1 py-2.5 text-xs first:pt-0">
                  <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                    <span className={r.severity === "high" ? "font-semibold text-rose-400" : "font-semibold text-amber-300"}>
                      [{r.severity.toUpperCase()}]
                    </span>
                    <span className="font-semibold text-slate-100">{r.rule_code}</span>
                    <span className="text-indigo-300">{r.scope}</span>
                  </div>
                  <p className="text-slate-300">{r.description}</p>
                  <div className="font-mono text-[11px] text-slate-500">
                    匹配模式：{r.pattern}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
