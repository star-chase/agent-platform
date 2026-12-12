import { useEffect, useMemo, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { FileUp, Loader2, Play, Sparkles, Trash2, X } from "lucide-react";
import { listDomains, submitWorkflow, uploadMaterial } from "../api/client";
import type { BrandSummaryItem, DomainSummary, MaterialUploadResult } from "../types/api";

interface WorkflowComposerProps {
  open: boolean;
  brands: BrandSummaryItem[];
  onClose: () => void;
  onCreated: (workflowId: string) => void;
}

const AD_CHANNELS = [
  { id: "xiaohongshu", label: "小红书" },
  { id: "douyin", label: "抖音" },
  { id: "wechat", label: "微信视频号" },
];

const AD_PRESETS = [
  {
    label: "露米双11 完整投放全案",
    playbook: "ad_campaign_full",
    brandId: "brand_lumi",
    budgetCny: "50000",
    aovCny: "299",
    channels: ["xiaohongshu", "douyin"],
    budgetUsd: "0.50",
    goal: "为露米敏感肌神经酰胺修护精华制定双11小红书与抖音整合投放全案：完成竞品实网调研、¥50000 预算拆分与 ROAS 测算、多渠道创意包撰写、广告法合规审校及沙箱投放。",
  },
  {
    label: "快速创意 + 广告法合规闭环",
    playbook: "ad_creative_compliance_fast",
    brandId: "brand_lumi",
    budgetCny: "30000",
    aovCny: "299",
    channels: ["xiaohongshu", "douyin"],
    budgetUsd: "0.25",
    goal: "为露米敏感肌修护精华快速产出小红书种草笔记与抖音短视频口播脚本，严格引用已登记功效报告并执行广告法与品牌红线审校。",
  },
];

const GENERAL_PRESETS = [
  {
    label: "并行双城对比",
    goal: "分别查询北京和上海的人口，计算两地人口之和与差值，最后撰写一段简明对比报告。",
    budgetUsd: "0.05",
  },
  {
    label: "HITL 高危审批流",
    goal: "调研 Python 和 Agent 的核心定位，整理一份简报，最后对外发布到公司全员邮件组。",
    budgetUsd: "0.08",
  },
];

export function WorkflowComposer({ open, brands, onClose, onCreated }: WorkflowComposerProps) {
  const [domains, setDomains] = useState<DomainSummary[]>([]);
  const [domain, setDomain] = useState<string>("ad_studio");
  const [playbookId, setPlaybookId] = useState<string>("ad_campaign_full");
  const [goal, setGoal] = useState(AD_PRESETS[0].goal);
  const [budgetUsd, setBudgetUsd] = useState(AD_PRESETS[0].budgetUsd);

  // ad_studio 品牌上下文参数
  const [brandId, setBrandId] = useState(AD_PRESETS[0].brandId);
  const [budgetCny, setBudgetCny] = useState(AD_PRESETS[0].budgetCny);
  const [aovCny, setAovCny] = useState(AD_PRESETS[0].aovCny);
  const [channels, setChannels] = useState<string[]>(AD_PRESETS[0].channels);

  // 素材简报上传状态
  const [uploadedBrief, setUploadedBrief] = useState<MaterialUploadResult | null>(null);
  const [uploading, setUploading] = useState(false);
  const [saveBriefToL3, setSaveBriefToL3] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    listDomains()
      .then((list) => setDomains(list))
      .catch(() => {
        // fallback to default local options
      });
  }, [open]);

  const activeDomainObj = useMemo(
    () => domains.find((d) => d.name === domain) ?? null,
    [domains, domain]
  );

  const availablePlaybooks = activeDomainObj?.playbooks ?? [];

  if (!open) return null;

  const handleDomainSwitch = (nextDomain: string) => {
    setDomain(nextDomain);
    setError(null);
    if (nextDomain === "ad_studio") {
      setPlaybookId("ad_campaign_full");
      setGoal(AD_PRESETS[0].goal);
      setBudgetUsd(AD_PRESETS[0].budgetUsd);
      setBrandId(brands[0]?.brand_id || AD_PRESETS[0].brandId);
    } else {
      setPlaybookId("");
      setGoal(GENERAL_PRESETS[0].goal);
      setBudgetUsd(GENERAL_PRESETS[0].budgetUsd);
    }
  };

  const toggleChannel = (ch: string) => {
    setChannels((prev) =>
      prev.includes(ch) ? (prev.length > 1 ? prev.filter((c) => c !== ch) : prev) : [...prev, ch]
    );
  };

  const handleFileChange = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      const text = await file.text();
      const res = await uploadMaterial({
        filename: file.name,
        content: text,
        brand_id: domain === "ad_studio" ? brandId.trim() || null : null,
        save_as_memory_category:
          domain === "ad_studio" && saveBriefToL3 && brandId.trim() ? "product_spec" : null,
      });
      setUploadedBrief(res);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const trimmed = goal.trim();
    if (!trimmed) {
      setError("请输入任务目标");
      return;
    }
    let parsedBudgetUsd: number | null = null;
    if (budgetUsd.trim()) {
      const n = Number(budgetUsd.trim());
      if (Number.isNaN(n) || n < 0) {
        setError("Token 预算上限必须是非负数字（留空表示不限量）");
        return;
      }
      parsedBudgetUsd = n;
    }

    const context: Record<string, unknown> = {};
    if (domain === "ad_studio") {
      if (brandId.trim()) context.brand_id = brandId.trim();
      const bCny = Number(budgetCny.trim());
      if (!Number.isNaN(bCny) && bCny > 0) context.budget_cny = bCny;
      const aCny = Number(aovCny.trim());
      if (!Number.isNaN(aCny) && aCny > 0) context.target_aov_cny = aCny;
      if (channels.length > 0) context.channels = channels;
    }
    if (uploadedBrief) {
      context.uploaded_brief_filename = uploadedBrief.filename;
      context.uploaded_brief_excerpt = uploadedBrief.brief_excerpt;
    }

    setSubmitting(true);
    setError(null);
    try {
      const res = await submitWorkflow({
        goal: trimmed,
        budget_usd: parsedBudgetUsd,
        domain,
        playbook_id: playbookId.trim() || null,
        context: Object.keys(context).length > 0 ? context : null,
      });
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
      <div className="flex max-h-[92vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-slate-800 bg-slate-900 shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-indigo-400" />
            <h2 className="text-sm font-semibold text-slate-100">
              新建多 Agent 任务工作流
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1 text-slate-400 transition-colors hover:bg-slate-800 hover:text-slate-200"
            aria-label="关闭窗口"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4 overflow-y-auto p-5">
          {/* 领域包分段选择器 */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-xs font-medium text-slate-300">
                领域工作台（DomainPack）
              </label>
              <div className="grid grid-cols-2 rounded-xl border border-slate-800 bg-slate-950 p-1">
                {[
                  { id: "ad_studio", label: "广告合规工作台" },
                  { id: "general", label: "通用编排引擎" },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => handleDomainSwitch(opt.id)}
                    className={`rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors ${
                      domain === opt.id
                        ? "bg-indigo-600 text-white"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-medium text-slate-300">
                执行编排模式（Playbook / 动态规划）
              </label>
              <select
                value={playbookId}
                onChange={(e) => setPlaybookId(e.target.value)}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 focus:border-indigo-400 focus:outline-none"
              >
                {availablePlaybooks.length > 0 ? (
                  availablePlaybooks.map((pb) => (
                    <option key={pb.id} value={pb.id}>
                      SOP: {pb.name} ({pb.id})
                    </option>
                  ))
                ) : domain === "ad_studio" ? (
                  <>
                    <option value="ad_campaign_full">SOP: 完整广告投放策划与创意合规 (5 节点)</option>
                    <option value="ad_creative_compliance_fast">SOP: 快速创意撰写与广告法合规闭环</option>
                  </>
                ) : null}
                <option value="">动态 Planner 自由拆解 DAG</option>
              </select>
            </div>
          </div>

          {/* 场景快速预设 */}
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-slate-400">快速预设：</span>
            {domain === "ad_studio"
              ? AD_PRESETS.map((p) => (
                  <button
                    key={p.label}
                    type="button"
                    onClick={() => {
                      setPlaybookId(p.playbook);
                      setBrandId(p.brandId);
                      setBudgetCny(p.budgetCny);
                      setAovCny(p.aovCny);
                      setChannels(p.channels);
                      setBudgetUsd(p.budgetUsd);
                      setGoal(p.goal);
                    }}
                    className="rounded-lg border border-slate-700/80 bg-slate-800/70 px-2.5 py-1 text-xs text-slate-200 transition-colors hover:border-indigo-400/60 hover:bg-indigo-500/15"
                  >
                    {p.label}
                  </button>
                ))
              : GENERAL_PRESETS.map((p) => (
                  <button
                    key={p.label}
                    type="button"
                    onClick={() => {
                      setGoal(p.goal);
                      setBudgetUsd(p.budgetUsd);
                    }}
                    className="rounded-lg border border-slate-700/80 bg-slate-800/70 px-2.5 py-1 text-xs text-slate-200 transition-colors hover:border-indigo-400/60 hover:bg-indigo-500/15"
                  >
                    {p.label}
                  </button>
                ))}
          </div>

          {/* ad_studio 品牌与投放参数 */}
          {domain === "ad_studio" && (
            <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-950/60 p-3.5">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-xs text-slate-400">
                    品牌 ID（L3/L4 隔离键）
                  </label>
                  <input
                    type="text"
                    list="known-brands-datalist"
                    value={brandId}
                    onChange={(e) => setBrandId(e.target.value)}
                    placeholder="brand_lumi"
                    className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-400 focus:outline-none"
                  />
                  <datalist id="known-brands-datalist">
                    {brands.map((b) => (
                      <option key={b.brand_id} value={b.brand_id} />
                    ))}
                  </datalist>
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">投放预算（CNY）</label>
                  <input
                    type="number"
                    min="1000"
                    value={budgetCny}
                    onChange={(e) => setBudgetCny(e.target.value)}
                    className="num-tabular w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-400 focus:outline-none"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">目标客单价（CNY）</label>
                  <input
                    type="number"
                    min="1"
                    value={aovCny}
                    onChange={(e) => setAovCny(e.target.value)}
                    className="num-tabular w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-400 focus:outline-none"
                  />
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-xs text-slate-400">目标投放渠道：</span>
                  {AD_CHANNELS.map((ch) => {
                    const active = channels.includes(ch.id);
                    return (
                      <label
                        key={ch.id}
                        className={`inline-flex cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs transition-colors ${
                          active
                            ? "border-indigo-500/60 bg-indigo-500/15 text-indigo-200"
                            : "border-slate-700 bg-slate-900 text-slate-400 hover:text-slate-200"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={active}
                          onChange={() => toggleChannel(ch.id)}
                          className="accent-indigo-500"
                        />
                        {ch.label}
                      </label>
                    );
                  })}
                </div>
              </div>
            </div>
          )}

          {/* 任务目标 */}
          <div>
            <label className="mb-1.5 block text-xs font-medium text-slate-300">
              任务目标（Goal）
            </label>
            <textarea
              rows={3}
              value={goal}
              onChange={(e) => setGoal(e.target.value)}
              placeholder="描述广告投放或研究目标..."
              className="w-full rounded-xl border border-slate-700 bg-slate-950 p-3 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-400 focus:outline-none"
            />
          </div>

          {/* 简报/素材文件上传 + Token 预算 */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <div className="mb-1.5 flex items-center justify-between">
                <label className="text-xs font-medium text-slate-300">
                  附加产品简报 / 素材文件（可选）
                </label>
                {domain === "ad_studio" && (
                  <label className="inline-flex cursor-pointer items-center gap-1 text-[11px] text-slate-400">
                    <input
                      type="checkbox"
                      checked={saveBriefToL3}
                      onChange={(e) => setSaveBriefToL3(e.target.checked)}
                      className="accent-indigo-500"
                    />
                    沉淀到品牌档案
                  </label>
                )}
              </div>
              <input
                ref={fileInputRef}
                type="file"
                accept=".md,.txt,.json,.csv"
                onChange={handleFileChange}
                className="hidden"
              />
              {uploadedBrief ? (
                <div className="flex items-center justify-between gap-2 rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
                  <span className="truncate font-mono">
                    {uploadedBrief.filename} ({uploadedBrief.char_count} 字)
                  </span>
                  <button
                    type="button"
                    onClick={() => setUploadedBrief(null)}
                    className="rounded p-1 text-emerald-300 hover:bg-emerald-500/20"
                    title="移除附件"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  disabled={uploading}
                  onClick={() => fileInputRef.current?.click()}
                  className="flex w-full items-center justify-center gap-2 rounded-xl border border-dashed border-slate-700 bg-slate-950/70 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-indigo-400/60 hover:text-indigo-200 disabled:opacity-50"
                >
                  {uploading ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <FileUp className="h-3.5 w-3.5" />
                  )}
                  上传 .md / .txt / .json 简报
                </button>
              )}
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-medium text-slate-300">
                LLM 成本预算上限 USD（90% 触发闸门）
              </label>
              <input
                type="text"
                value={budgetUsd}
                onChange={(e) => setBudgetUsd(e.target.value)}
                placeholder="例如 0.50（留空表示不限量）"
                className="num-tabular w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-400 focus:outline-none"
              />
            </div>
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
              className="rounded-lg border border-slate-700 px-3.5 py-2 text-xs font-medium text-slate-300 transition-colors hover:bg-slate-800"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white transition-colors hover:bg-indigo-500 disabled:opacity-50"
            >
              {submitting ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  提交并初始化 DAG...
                </>
              ) : (
                <>
                  <Play className="h-3.5 w-3.5" />
                  {playbookId ? "按 SOP 立即启动" : "动态规划并启动"}
                </>
              )}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
