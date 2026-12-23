import { useEffect, useMemo, useRef, useState, type ChangeEvent, type DragEvent, type FormEvent } from "react";
import { FileUp, Loader2, Play, Sparkles, Trash2, X } from "lucide-react";
import { listDomains, submitWorkflow, uploadMaterial } from "../api/client";
import type { BrandSummaryItem, DomainSummary, MaterialUploadResult } from "../types/api";
import { channelBadgeStyle } from "./StatusBadge";
import { useToast } from "./Toast";

export interface ComposerInitialPreset {
  domain?: string;
  playbookId?: string;
  brandId?: string;
  budgetCny?: string;
  aovCny?: string;
  channels?: string[];
  budgetUsd?: string;
  goal?: string;
}

interface WorkflowComposerProps {
  open: boolean;
  brands: BrandSummaryItem[];
  initialPreset?: ComposerInitialPreset | null;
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
    desc: "竞品实网调研 ∥ 预算拆分 → 创意包 ⇄ 合规审校 → HITL 投放",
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
    desc: "跳过调研直入创意撰写，双轮 Critic–Revise 审校收敛",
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
    desc: "并行检索双城数据 → 数值计算 → 综合对比报告",
    goal: "分别查询北京和上海的人口，计算两地人口之和与差值，最后撰写一段简明对比报告。",
    budgetUsd: "0.05",
  },
  {
    label: "HITL 高危审批流",
    desc: "调研整理简报 → 触发人工审批门控 → 对外发布",
    goal: "调研 Python 和 Agent 的核心定位，整理一份简报，最后对外发布到公司全员邮件组。",
    budgetUsd: "0.08",
  },
];

const CNY_QUICK = ["20000", "50000", "100000"];
const USD_QUICK = [
  { value: "0.25", label: "$0.25" },
  { value: "0.50", label: "$0.50" },
  { value: "1.00", label: "$1.00" },
  { value: "", label: "不限" },
];

/** Compact SVG pipeline preview inside the template selector */
function MiniDagPreview({ kind }: { kind: "full" | "fast" | "dynamic" }) {
  if (kind === "full") {
    return (
      <svg viewBox="0 0 210 48" className="h-11 w-full" aria-hidden="true">
        <path d="M40 14 L78 24 M40 34 L78 24 M112 24 L132 24 M166 24 L182 24" stroke="var(--edge-muted)" strokeWidth="1.5" fill="none" />
        <path d="M148 16 Q128 2 104 16" stroke="var(--warn)" strokeWidth="1.3" strokeDasharray="3 2" fill="none" />
        <rect x="4" y="6" width="36" height="14" rx="4" fill="var(--info-soft)" stroke="var(--info-border)" />
        <text x="22" y="16" textAnchor="middle" fontSize="7" fill="var(--info-text)">调研</text>
        <rect x="4" y="28" width="36" height="14" rx="4" fill="var(--accent-soft)" stroke="var(--accent-border)" />
        <text x="22" y="38" textAnchor="middle" fontSize="7" fill="var(--accent-text)">预算</text>
        <rect x="78" y="17" width="34" height="14" rx="4" fill="var(--success-soft)" stroke="var(--success-border)" />
        <text x="95" y="27" textAnchor="middle" fontSize="7" fill="var(--success-text)">创意</text>
        <rect x="132" y="17" width="34" height="14" rx="4" fill="var(--danger-soft)" stroke="var(--danger-border)" />
        <text x="149" y="27" textAnchor="middle" fontSize="7" fill="var(--danger-text)">审校</text>
        <rect x="182" y="17" width="24" height="14" rx="4" fill="var(--warn-soft)" stroke="var(--warn-border)" />
        <text x="194" y="27" textAnchor="middle" fontSize="6.5" fill="var(--warn-text)">投放</text>
      </svg>
    );
  }
  if (kind === "fast") {
    return (
      <svg viewBox="0 0 210 40" className="h-9 w-full" aria-hidden="true">
        <path d="M84 22 L126 22" stroke="var(--edge-muted)" strokeWidth="1.5" fill="none" />
        <path d="M148 14 Q112 1 68 14" stroke="var(--warn)" strokeWidth="1.3" strokeDasharray="3 2" fill="none" />
        <rect x="30" y="14" width="54" height="16" rx="5" fill="var(--success-soft)" stroke="var(--success-border)" />
        <text x="57" y="25" textAnchor="middle" fontSize="8" fill="var(--success-text)">创意撰写</text>
        <rect x="126" y="14" width="54" height="16" rx="5" fill="var(--danger-soft)" stroke="var(--danger-border)" />
        <text x="153" y="25" textAnchor="middle" fontSize="8" fill="var(--danger-text)">合规审校</text>
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 210 38" className="h-8 w-full" aria-hidden="true">
      <path d="M62 19 L94 19 M132 19 L160 19" stroke="var(--edge-muted)" strokeWidth="1.5" strokeDasharray="2 2" fill="none" />
      <rect x="14" y="11" width="48" height="16" rx="5" fill="var(--info-soft)" stroke="var(--info-border)" />
      <text x="38" y="22" textAnchor="middle" fontSize="7.5" fill="var(--info-text)">Planner</text>
      <rect x="94" y="11" width="38" height="16" rx="5" fill="var(--accent-soft)" stroke="var(--accent-border)" />
      <text x="113" y="22" textAnchor="middle" fontSize="7.5" fill="var(--accent-text)">DAG</text>
      <rect x="160" y="11" width="38" height="16" rx="5" fill="var(--success-soft)" stroke="var(--success-border)" />
      <text x="179" y="22" textAnchor="middle" fontSize="7.5" fill="var(--success-text)">产出</text>
    </svg>
  );
}

export function WorkflowComposer({
  open,
  brands,
  initialPreset,
  onClose,
  onCreated,
}: WorkflowComposerProps) {
  const toast = useToast();
  const [domains, setDomains] = useState<DomainSummary[]>([]);
  const [domain, setDomain] = useState<string>("ad_studio");
  const [playbookId, setPlaybookId] = useState<string>("ad_campaign_full");
  const [goal, setGoal] = useState(AD_PRESETS[0].goal);
  const [budgetUsd, setBudgetUsd] = useState(AD_PRESETS[0].budgetUsd);

  const [brandId, setBrandId] = useState(AD_PRESETS[0].brandId);
  const [budgetCny, setBudgetCny] = useState(AD_PRESETS[0].budgetCny);
  const [aovCny, setAovCny] = useState(AD_PRESETS[0].aovCny);
  const [channels, setChannels] = useState<string[]>(AD_PRESETS[0].channels);

  const [uploadedBrief, setUploadedBrief] = useState<MaterialUploadResult | null>(null);
  const [uploading, setUploading] = useState(false);
  const [dragActive, setDragActive] = useState(false);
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

  useEffect(() => {
    if (!open || !initialPreset) return;
    if (initialPreset.domain) setDomain(initialPreset.domain);
    if (initialPreset.playbookId !== undefined) setPlaybookId(initialPreset.playbookId);
    if (initialPreset.brandId) setBrandId(initialPreset.brandId);
    if (initialPreset.budgetCny) setBudgetCny(initialPreset.budgetCny);
    if (initialPreset.aovCny) setAovCny(initialPreset.aovCny);
    if (initialPreset.channels) setChannels(initialPreset.channels);
    if (initialPreset.budgetUsd !== undefined) setBudgetUsd(initialPreset.budgetUsd);
    if (initialPreset.goal) setGoal(initialPreset.goal);
  }, [open, initialPreset]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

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

  const processFile = async (file: File) => {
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
      toast.push(`已上传简报 ${res.filename}（${res.char_count} 字）`, "success");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const handleFileChange = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) void processFile(file);
  };

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragActive(false);
    const file = e.dataTransfer.files?.[0];
    if (file) void processFile(file);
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
      toast.push(`工作流已启动 (${res.workflow_id.slice(0, 8)})`, "success");
      onCreated(res.workflow_id);
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ backgroundColor: "var(--bg-overlay)", backdropFilter: "blur(6px)" }}
      onClick={onClose}
    >
      <div
        className="animate-modal-in flex max-h-[90vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-default)",
          boxShadow: "var(--shadow-lg)",
        }}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label="新建工作流"
      >
        {/* Header */}
        <div
          className="flex items-center justify-between border-b px-5 py-3.5"
          style={{ borderColor: "var(--border-subtle)" }}
        >
          <div className="flex items-center gap-2.5">
            <span
              className="flex h-7 w-7 items-center justify-center rounded-lg border"
              style={{
                backgroundColor: "var(--accent-soft)",
                borderColor: "var(--accent-border)",
                color: "var(--accent-text)",
              }}
            >
              <Sparkles className="h-4 w-4" />
            </span>
            <div>
              <h2 className="text-sm font-semibold" style={{ color: "var(--text-primary)" }}>
                新建工作流
              </h2>
              <p className="text-[11px]" style={{ color: "var(--text-muted)" }}>
                选择行业 SOP 模板或交由动态 Planner 拆解 DAG
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="btn-ghost rounded-lg p-1.5"
            aria-label="关闭窗口"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* 2-column body */}
        <form onSubmit={(e) => void handleSubmit(e)} className="flex min-h-0 flex-1 flex-col md:flex-row">
          {/* Left column: Domain + Template picker */}
          <div
            className="w-full shrink-0 space-y-4 overflow-y-auto border-b p-4 md:w-72 md:border-b-0 md:border-r"
            style={{
              backgroundColor: "var(--bg-shell)",
              borderColor: "var(--border-subtle)",
            }}
          >
            <div>
              <div
                className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider"
                style={{ color: "var(--text-muted)" }}
              >
                工作台领域
              </div>
              <div className="surface-inset grid grid-cols-2 rounded-xl p-0.5 text-xs">
                {[
                  { id: "ad_studio", label: "广告合规" },
                  { id: "general", label: "通用编排" },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => handleDomainSwitch(opt.id)}
                    className="rounded-lg py-1.5 font-medium transition-colors"
                    style={{
                      backgroundColor: domain === opt.id ? "var(--bg-surface)" : "transparent",
                      color: domain === opt.id ? "var(--text-primary)" : "var(--text-muted)",
                      boxShadow: domain === opt.id ? "var(--shadow-sm)" : "none",
                    }}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="space-y-2">
              <div
                className="text-[10px] font-semibold uppercase tracking-wider"
                style={{ color: "var(--text-muted)" }}
              >
                推荐模板 & 拓扑预览
              </div>
              {domain === "ad_studio" ? (
                <>
                  {AD_PRESETS.map((p) => {
                    const active = playbookId === p.playbook;
                    return (
                      <button
                        key={p.playbook}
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
                        className="w-full rounded-xl border p-3 text-left transition-all"
                        style={{
                          backgroundColor: active ? "var(--bg-surface)" : "transparent",
                          borderColor: active ? "var(--accent)" : "var(--border-subtle)",
                          boxShadow: active ? "0 0 0 2px var(--accent-soft)" : "none",
                        }}
                      >
                        <div className="text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
                          {p.label}
                        </div>
                        <p className="mt-0.5 text-[11px] leading-snug" style={{ color: "var(--text-muted)" }}>
                          {p.desc}
                        </p>
                        <div className="mt-2">
                          <MiniDagPreview kind={p.playbook === "ad_campaign_full" ? "full" : "fast"} />
                        </div>
                      </button>
                    );
                  })}
                  <button
                    type="button"
                    onClick={() => setPlaybookId("")}
                    className="w-full rounded-xl border p-3 text-left transition-all"
                    style={{
                      backgroundColor: playbookId === "" ? "var(--bg-surface)" : "transparent",
                      borderColor: playbookId === "" ? "var(--accent)" : "var(--border-subtle)",
                      boxShadow: playbookId === "" ? "0 0 0 2px var(--accent-soft)" : "none",
                    }}
                  >
                    <div className="text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
                      动态 Planner 自由拆解
                    </div>
                    <p className="mt-0.5 text-[11px]" style={{ color: "var(--text-muted)" }}>
                      根据目标自动规划 DAG 节点与依赖
                    </p>
                    <div className="mt-2">
                      <MiniDagPreview kind="dynamic" />
                    </div>
                  </button>
                </>
              ) : (
                GENERAL_PRESETS.map((p) => (
                  <button
                    key={p.label}
                    type="button"
                    onClick={() => {
                      setPlaybookId("");
                      setGoal(p.goal);
                      setBudgetUsd(p.budgetUsd);
                    }}
                    className="w-full rounded-xl border p-3 text-left transition-all hover:border-[var(--border-strong)]"
                    style={{
                      backgroundColor: goal === p.goal ? "var(--bg-surface)" : "transparent",
                      borderColor: goal === p.goal ? "var(--accent)" : "var(--border-subtle)",
                    }}
                  >
                    <div className="text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
                      {p.label}
                    </div>
                    <p className="mt-0.5 text-[11px] leading-snug" style={{ color: "var(--text-muted)" }}>
                      {p.desc}
                    </p>
                  </button>
                ))
              )}

              {availablePlaybooks.length > 0 && domain === "ad_studio" && (
                <div className="pt-1">
                  <label className="mb-1 block text-[10px]" style={{ color: "var(--text-muted)" }}>
                    或手动指定 Playbook
                  </label>
                  <select
                    value={playbookId}
                    onChange={(e) => setPlaybookId(e.target.value)}
                    className="input-field w-full rounded-lg px-2 py-1.5 font-mono text-[11px]"
                  >
                    {availablePlaybooks.map((pb) => (
                      <option key={pb.id} value={pb.id}>
                        {pb.name}
                      </option>
                    ))}
                    <option value="">动态 Planner</option>
                  </select>
                </div>
              )}
            </div>
          </div>

          {/* Right column: Parameters & submit */}
          <div className="flex min-w-0 flex-1 flex-col overflow-y-auto p-5">
            <div className="flex-1 space-y-4">
              {domain === "ad_studio" && (
                <div className="space-y-3">
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    <div>
                      <label className="mb-1 block text-[11px] font-medium" style={{ color: "var(--text-secondary)" }}>
                        品牌 ID
                      </label>
                      <input
                        type="text"
                        list="known-brands-datalist"
                        value={brandId}
                        onChange={(e) => setBrandId(e.target.value)}
                        placeholder="brand_lumi"
                        className="input-field w-full rounded-xl px-3 py-2 font-mono text-xs"
                      />
                      <datalist id="known-brands-datalist">
                        {brands.map((b) => (
                          <option key={b.brand_id} value={b.brand_id} />
                        ))}
                      </datalist>
                    </div>
                    <div>
                      <div className="mb-1 flex items-center justify-between">
                        <label className="text-[11px] font-medium" style={{ color: "var(--text-secondary)" }}>
                          投放预算 (CNY)
                        </label>
                        <div className="flex gap-1">
                          {CNY_QUICK.map((val) => (
                            <button
                              key={val}
                              type="button"
                              onClick={() => setBudgetCny(val)}
                              className="font-mono text-[10px] hover:underline"
                              style={{ color: budgetCny === val ? "var(--accent-text)" : "var(--text-muted)" }}
                            >
                              {Number(val) / 1000}k
                            </button>
                          ))}
                        </div>
                      </div>
                      <input
                        type="number"
                        min="1000"
                        value={budgetCny}
                        onChange={(e) => setBudgetCny(e.target.value)}
                        className="input-field num-tabular w-full rounded-xl px-3 py-2 font-mono text-xs"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-[11px] font-medium" style={{ color: "var(--text-secondary)" }}>
                        客单价 (CNY)
                      </label>
                      <input
                        type="number"
                        min="1"
                        value={aovCny}
                        onChange={(e) => setAovCny(e.target.value)}
                        className="input-field num-tabular w-full rounded-xl px-3 py-2 font-mono text-xs"
                      />
                    </div>
                  </div>

                  <div>
                    <span className="mb-1.5 block text-[11px] font-medium" style={{ color: "var(--text-secondary)" }}>
                      目标投放渠道
                    </span>
                    <div className="flex flex-wrap gap-2">
                      {AD_CHANNELS.map((ch) => {
                        const active = channels.includes(ch.id);
                        return (
                          <button
                            key={ch.id}
                            type="button"
                            onClick={() => toggleChannel(ch.id)}
                            className="rounded-full border px-3 py-1 text-xs font-medium transition-all"
                            style={
                              active
                                ? channelBadgeStyle(ch.id)
                                : {
                                    backgroundColor: "var(--bg-inset)",
                                    borderColor: "var(--border-subtle)",
                                    color: "var(--text-muted)",
                                  }
                            }
                          >
                            {active ? "✓ " : ""}
                            {ch.label}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                </div>
              )}

              <div>
                <label className="mb-1.5 block text-[11px] font-medium" style={{ color: "var(--text-secondary)" }}>
                  任务目标
                </label>
                <textarea
                  rows={4}
                  value={goal}
                  onChange={(e) => setGoal(e.target.value)}
                  placeholder="描述希望 Agent 团队完成的投放策划或研究目标..."
                  className="input-field w-full rounded-xl p-3 text-xs leading-relaxed"
                />
              </div>

              {/* Drag-and-drop file upload + USD budget */}
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <div className="mb-1.5 flex items-center justify-between">
                    <label className="text-[11px] font-medium" style={{ color: "var(--text-secondary)" }}>
                      产品简报附件（可选）
                    </label>
                    {domain === "ad_studio" && (
                      <label className="inline-flex cursor-pointer items-center gap-1 text-[10px]" style={{ color: "var(--text-muted)" }}>
                        <input
                          type="checkbox"
                          checked={saveBriefToL3}
                          onChange={(e) => setSaveBriefToL3(e.target.checked)}
                          className="accent-[var(--accent)]"
                        />
                        同步至 L3 档案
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
                    <div
                      className="flex items-center justify-between gap-2 rounded-xl border px-3 py-2.5 text-xs"
                      style={{
                        backgroundColor: "var(--success-soft)",
                        borderColor: "var(--success-border)",
                        color: "var(--success-text)",
                      }}
                    >
                      <span className="truncate font-mono">
                        {uploadedBrief.filename} ({uploadedBrief.char_count} 字)
                      </span>
                      <button
                        type="button"
                        onClick={() => setUploadedBrief(null)}
                        className="btn-ghost rounded p-1"
                        title="移除附件"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ) : (
                    <div
                      onDragOver={(e) => {
                        e.preventDefault();
                        setDragActive(true);
                      }}
                      onDragLeave={() => setDragActive(false)}
                      onDrop={handleDrop}
                      onClick={() => fileInputRef.current?.click()}
                      className="flex cursor-pointer items-center justify-center gap-2 rounded-xl border border-dashed px-3 py-2.5 text-xs transition-colors"
                      style={{
                        backgroundColor: dragActive ? "var(--accent-soft)" : "var(--bg-inset)",
                        borderColor: dragActive ? "var(--accent)" : "var(--border-default)",
                        color: dragActive ? "var(--accent-text)" : "var(--text-secondary)",
                      }}
                    >
                      {uploading ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <FileUp className="h-3.5 w-3.5" />
                      )}
                      <span>{dragActive ? "松开以上传文件" : "拖拽或点击上传 .md / .txt / .json"}</span>
                    </div>
                  )}
                </div>

                <div>
                  <div className="mb-1.5 flex items-center justify-between">
                    <label className="text-[11px] font-medium" style={{ color: "var(--text-secondary)" }}>
                      LLM 预算上限 (USD)
                    </label>
                    <div className="flex gap-1.5">
                      {USD_QUICK.map((u) => (
                        <button
                          key={u.label}
                          type="button"
                          onClick={() => setBudgetUsd(u.value)}
                          className="font-mono text-[10px] hover:underline"
                          style={{ color: budgetUsd === u.value ? "var(--accent-text)" : "var(--text-muted)" }}
                        >
                          {u.label}
                        </button>
                      ))}
                    </div>
                  </div>
                  <input
                    type="text"
                    value={budgetUsd}
                    onChange={(e) => setBudgetUsd(e.target.value)}
                    placeholder="0.50（留空不限量，90% 触发闸门）"
                    className="input-field num-tabular w-full rounded-xl px-3 py-2.5 font-mono text-xs"
                  />
                </div>
              </div>

              {error && (
                <div
                  className="rounded-xl border px-3 py-2 text-xs"
                  style={{
                    backgroundColor: "var(--danger-soft)",
                    borderColor: "var(--danger-border)",
                    color: "var(--danger-text)",
                  }}
                >
                  {error}
                </div>
              )}
            </div>

            <div
              className="mt-5 flex items-center justify-end gap-2 border-t pt-3.5"
              style={{ borderColor: "var(--border-subtle)" }}
            >
              <button
                type="button"
                onClick={onClose}
                className="btn-secondary rounded-xl px-4 py-2 text-xs font-medium"
              >
                取消
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="btn-primary inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-xs font-semibold"
              >
                {submitting ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    正在启动...
                  </>
                ) : (
                  <>
                    <Play className="h-3.5 w-3.5" />
                    {playbookId ? "按模板立即启动" : "动态规划并启动"}
                  </>
                )}
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
