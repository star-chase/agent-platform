import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileCode2,
  GitCompare,
  Layers,
  Loader2,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";
import { checkAdCompliance } from "../api/client";
import type {
  ArtifactRecord,
  ComplianceCheckResult,
  ComplianceViolation,
} from "../types/api";
import { collapseDiffContext, computeLineDiff } from "../utils/diff";
import { CopyButton } from "./CopyButton";
import {
  channelBadgeStyle,
  formatChannelLabel,
  ScoreRing,
} from "./StatusBadge";
import { useToast } from "./Toast";

interface ArtifactsPanelProps {
  artifacts: ArtifactRecord[];
  brandId?: string | null;
  channels?: string[] | null;
}

interface CreativeUnit {
  channel?: string;
  headline?: string;
  body?: string;
  cta?: string;
  storyboard?: string[];
  used_claims?: string[];
  evidence_refs?: string[];
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Inline highlight of compliance violations; clicking reveals the rule detail. */
function highlightViolations(
  text: string,
  violations: ComplianceViolation[],
  onInspectViolation?: (v: ComplianceViolation) => void
): ReactNode {
  if (!text || violations.length === 0) return text;
  const tokens = Array.from(
    new Set(
      violations
        .map((v) => v.matched_text?.trim())
        .filter((t): t is string => Boolean(t && t.length >= 1))
    )
  ).sort((a, b) => b.length - a.length);
  if (tokens.length === 0) return text;

  const pattern = new RegExp(`(${tokens.map(escapeRegExp).join("|")})`, "gi");
  const parts = text.split(pattern);
  return parts.map((part, idx) => {
    const matched = violations.find(
      (v) => v.matched_text && v.matched_text.toLowerCase() === part.toLowerCase()
    );
    if (!matched) return <span key={idx}>{part}</span>;
    const isHigh = matched.severity === "high";
    return (
      <mark
        key={idx}
        onClick={() => onInspectViolation?.(matched)}
        title={`${matched.rule}: ${matched.detail}（点击查看建议）`}
        className="cursor-pointer rounded px-1 py-0.5 font-medium underline underline-offset-2 transition-opacity hover:opacity-80"
        style={{
          backgroundColor: isHigh ? "var(--danger-soft)" : "var(--warn-soft)",
          color: isHigh ? "var(--danger-text)" : "var(--warn-text)",
          textDecorationStyle: isHigh ? "wavy" : "dotted",
        }}
      >
        {part}
      </mark>
    );
  });
}

function extractCreativePack(content: unknown): {
  campaign_theme?: string;
  summary?: string;
  creatives: CreativeUnit[];
} | null {
  if (!content || typeof content !== "object") return null;
  const obj = content as Record<string, unknown>;
  if (!Array.isArray(obj.creatives)) return null;
  return {
    campaign_theme: typeof obj.campaign_theme === "string" ? obj.campaign_theme : undefined,
    summary: typeof obj.summary === "string" ? obj.summary : undefined,
    creatives: obj.creatives.filter((c): c is CreativeUnit => Boolean(c && typeof c === "object")),
  };
}

function extractComplianceReport(content: unknown): {
  verdict?: string;
  score?: number;
  summary?: string;
  issues: ComplianceViolation[];
} | null {
  if (!content || typeof content !== "object") return null;
  const obj = content as Record<string, unknown>;
  if (typeof obj.verdict !== "string") return null;
  const rawIssues = Array.isArray(obj.issues) ? obj.issues : [];
  return {
    verdict: obj.verdict,
    score: typeof obj.score === "number" ? obj.score : undefined,
    summary: typeof obj.summary === "string" ? obj.summary : undefined,
    issues: rawIssues.filter((i): i is ComplianceViolation => Boolean(i && typeof i === "object")),
  };
}

function downloadTextFile(filename: string, content: string, mime = "application/json") {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function formatCreativeAsText(unit: CreativeUnit): string {
  const lines = [`[${formatChannelLabel(unit.channel)}]`];
  if (unit.headline) lines.push(`标题：${unit.headline}`);
  if (unit.body) lines.push(`\n${unit.body}`);
  if (unit.storyboard && unit.storyboard.length > 0) {
    lines.push("\n分镜脚本：");
    unit.storyboard.forEach((s, i) => lines.push(`${i + 1}. ${s}`));
  }
  if (unit.cta) lines.push(`\nCTA：${unit.cta}`);
  return lines.join("\n");
}

export function ArtifactsPanel({ artifacts, brandId, channels }: ArtifactsPanelProps) {
  const toast = useToast();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<"structured" | "diff" | "raw">("structured");
  const [collapseDiff, setCollapseDiff] = useState(true);
  const [scanResult, setScanResult] = useState<ComplianceCheckResult | null>(null);
  const [scanning, setScanning] = useState(false);
  const [inspectedViolation, setInspectedViolation] = useState<ComplianceViolation | null>(null);

  // Quick compliance sandbox
  const [sandboxOpen, setSandboxOpen] = useState(false);
  const [sandboxCopy, setSandboxCopy] = useState("");
  const [sandboxResult, setSandboxResult] = useState<ComplianceCheckResult | null>(null);
  const [sandboxBusy, setSandboxBusy] = useState(false);

  const grouped = useMemo(() => {
    const map = new Map<string, ArtifactRecord[]>();
    for (const art of artifacts) {
      const list = map.get(art.node_id) ?? [];
      list.push(art);
      map.set(art.node_id, list);
    }
    return Array.from(map.entries()).map(([nodeId, list]) => ({
      nodeId,
      versions: [...list].sort((a, b) => a.version - b.version),
    }));
  }, [artifacts]);

  useEffect(() => {
    if (artifacts.length === 0) {
      setSelectedId(null);
      return;
    }
    if (!selectedId || !artifacts.some((a) => a.id === selectedId)) {
      const creative = [...artifacts].reverse().find((a) => a.artifact_type === "creative_pack");
      setSelectedId(creative?.id ?? artifacts[artifacts.length - 1].id);
    }
  }, [artifacts, selectedId]);

  useEffect(() => {
    setScanResult(null);
    setInspectedViolation(null);
  }, [selectedId]);

  const activeArt = useMemo(
    () => artifacts.find((a) => a.id === selectedId) ?? null,
    [artifacts, selectedId]
  );

  const previousVersion = useMemo(() => {
    if (!activeArt) return null;
    const sameNode = artifacts
      .filter((a) => a.node_id === activeArt.node_id && a.version < activeArt.version)
      .sort((a, b) => b.version - a.version);
    return sameNode[0] ?? null;
  }, [artifacts, activeArt]);

  useEffect(() => {
    if (viewMode === "diff" && !previousVersion) {
      setViewMode("structured");
    }
  }, [viewMode, previousVersion]);

  const diffResult = useMemo(() => {
    if (!activeArt || !previousVersion || viewMode !== "diff") return null;
    return computeLineDiff(
      JSON.stringify(previousVersion.content, null, 2),
      JSON.stringify(activeArt.content, null, 2)
    );
  }, [activeArt, previousVersion, viewMode]);

  const displayedDiffRows = useMemo(() => {
    if (!diffResult) return [];
    return collapseDiff ? collapseDiffContext(diffResult.rows, 3) : diffResult.rows;
  }, [diffResult, collapseDiff]);

  const linkedAuditIssues = useMemo<ComplianceViolation[]>(() => {
    if (scanResult) return scanResult.violations;
    const reports = artifacts.filter(
      (a) => a.artifact_type === "compliance_report" || a.node_id === "ad_compliance_auditor"
    );
    if (reports.length === 0) return [];
    const versionMatch = activeArt
      ? reports.find((a) => a.version === activeArt.version)
      : undefined;
    const audit = versionMatch ?? reports[reports.length - 1];
    const parsed = audit ? extractComplianceReport(audit.content) : null;
    return parsed?.issues ?? [];
  }, [artifacts, scanResult, activeArt]);

  const handleRunComplianceScan = async () => {
    if (!activeArt) return;
    setScanning(true);
    try {
      const payloadContent =
        typeof activeArt.content === "string" ||
        (activeArt.content && typeof activeArt.content === "object")
          ? (activeArt.content as string | Record<string, unknown>)
          : JSON.stringify(activeArt.content);
      const res = await checkAdCompliance({
        content: payloadContent,
        brand_id: brandId ?? null,
        channels: channels ?? null,
      });
      setScanResult(res);
      toast.push(
        res.passed ? `合规复检通过 (${res.score}/100)` : `发现 ${res.violations.length} 项合规问题`,
        res.passed ? "success" : "warning"
      );
    } catch (err: unknown) {
      toast.push(err instanceof Error ? err.message : "复检失败", "error");
    } finally {
      setScanning(false);
    }
  };

  const handleSandboxCheck = async () => {
    if (!sandboxCopy.trim()) return;
    setSandboxBusy(true);
    try {
      const res = await checkAdCompliance({
        content: sandboxCopy,
        brand_id: brandId ?? null,
        channels: channels && channels.length > 0 ? channels : ["xiaohongshu", "douyin"],
      });
      setSandboxResult(res);
    } catch (err: unknown) {
      toast.push(err instanceof Error ? err.message : "扫描失败", "error");
    } finally {
      setSandboxBusy(false);
    }
  };

  const creativePack = activeArt ? extractCreativePack(activeArt.content) : null;
  const complianceReport = activeArt ? extractComplianceReport(activeArt.content) : null;
  const activeJson = activeArt ? JSON.stringify(activeArt.content, null, 2) : "";

  return (
    <div className="flex h-full flex-col gap-3 overflow-hidden">
      {/* Top toolbar */}
      <div className="surface-card flex flex-wrap items-center justify-between gap-2 rounded-2xl px-4 py-2.5">
        <div className="flex items-center gap-2 text-xs">
          <Layers className="h-4 w-4" style={{ color: "var(--accent-text)" }} />
          <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
            L2 共享黑板
          </span>
          <span className="num-tabular font-mono text-[11px]" style={{ color: "var(--text-muted)" }}>
            {artifacts.length} 版本 · {grouped.length} 节点
          </span>
        </div>
        <button
          type="button"
          onClick={() => setSandboxOpen((v) => !v)}
          className="btn-secondary inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium"
          style={
            sandboxOpen
              ? {
                  borderColor: "var(--accent-border)",
                  backgroundColor: "var(--accent-soft)",
                  color: "var(--accent-text)",
                }
              : undefined
          }
        >
          <ShieldCheck className="h-3.5 w-3.5" style={{ color: "var(--success)" }} />
          {sandboxOpen ? "收起合规快检" : "即时文案合规快检"}
        </button>
      </div>

      {/* Expandable ad-hoc compliance sandbox */}
      {sandboxOpen && (
        <div className="surface-card animate-fade-up space-y-3 rounded-2xl p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs">
              <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                广告法 / 渠道 / 品牌红线确定性快检
              </span>
              <span className="ml-2 font-mono text-[11px]" style={{ color: "var(--text-muted)" }}>
                brand: {brandId || "仅全局规则"}
              </span>
            </div>
            <button
              type="button"
              disabled={sandboxBusy || !sandboxCopy.trim()}
              onClick={() => void handleSandboxCheck()}
              className="btn-primary inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-semibold"
            >
              {sandboxBusy ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <ShieldCheck className="h-3.5 w-3.5" />
              )}
              执行扫描
            </button>
          </div>
          <textarea
            rows={2}
            value={sandboxCopy}
            onChange={(e) => setSandboxCopy(e.target.value)}
            placeholder="粘贴待发布广告文案（如「全网第一根治敏感肌，闭眼冲抗老神瓶，加微信领优惠」）..."
            className="input-field w-full rounded-xl p-3 text-xs leading-relaxed"
          />
          {sandboxResult && (
            <div
              className="flex flex-col gap-3 border-t pt-3 sm:flex-row sm:items-start"
              style={{ borderColor: "var(--border-subtle)" }}
            >
              <div className="flex items-center gap-3">
                <ScoreRing score={sandboxResult.score} size={58} />
                <div className="sm:hidden">
                  <div
                    className="text-xs font-semibold"
                    style={{ color: sandboxResult.passed ? "var(--success-text)" : "var(--danger-text)" }}
                  >
                    {sandboxResult.recommended_verdict}
                  </div>
                  <div className="text-[11px]" style={{ color: "var(--text-muted)" }}>
                    {sandboxResult.violations.length} 项命中
                  </div>
                </div>
              </div>
              <div className="min-w-0 flex-1 space-y-2 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span
                    className="font-semibold"
                    style={{
                      color: sandboxResult.passed ? "var(--success-text)" : "var(--danger-text)",
                    }}
                  >
                    {sandboxResult.summary}
                  </span>
                  <span className="font-mono text-[11px]" style={{ color: "var(--text-muted)" }}>
                    {sandboxResult.recommended_verdict} · 已检 {sandboxResult.rules_checked} 条规则
                  </span>
                </div>
                <div className="surface-inset rounded-xl p-3 leading-relaxed">
                  {highlightViolations(sandboxCopy, sandboxResult.violations, setInspectedViolation)}
                </div>
                {sandboxResult.violations.length > 0 && (
                  <div className="grid gap-1.5 sm:grid-cols-2">
                    {sandboxResult.violations.map((v, i) => (
                      <div
                        key={i}
                        className="rounded-lg border px-2.5 py-1.5 text-[11px]"
                        style={{
                          backgroundColor: v.severity === "high" ? "var(--danger-soft)" : "var(--warn-soft)",
                          borderColor: v.severity === "high" ? "var(--danger-border)" : "var(--warn-border)",
                        }}
                      >
                        <div className="font-mono font-semibold" style={{ color: v.severity === "high" ? "var(--danger-text)" : "var(--warn-text)" }}>
                          {v.rule} · 「{v.matched_text}」
                        </div>
                        <div className="mt-0.5" style={{ color: "var(--text-secondary)" }}>
                          建议：{v.suggestion}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      )}

      {artifacts.length === 0 ? (
        <div
          className="surface-card flex flex-1 flex-col items-center justify-center rounded-2xl border-dashed p-10 text-center"
          style={{ borderColor: "var(--border-default)", color: "var(--text-muted)" }}
        >
          <Layers className="mb-3 h-8 w-8 opacity-35" />
          <p className="text-sm font-medium" style={{ color: "var(--text-secondary)" }}>
            当前工作流尚无 L2 黑板产物
          </p>
          <p className="mt-1 max-w-sm text-xs leading-relaxed">
            节点输出结构化创意包、预算测算、审校报告或上传简报后，版本化产物会出现在这里并支持 LCS Diff 与渠道预览。
          </p>
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden md:flex-row">
          {/* Left version directory */}
          <div className="surface-card w-full shrink-0 space-y-2.5 overflow-y-auto rounded-2xl p-2.5 md:w-60">
            {grouped.map((group) => (
              <div key={group.nodeId} className="space-y-1">
                <div
                  className="px-2 pt-1 font-mono text-[10px] font-semibold uppercase tracking-wide"
                  style={{ color: "var(--text-muted)" }}
                >
                  {group.nodeId}
                </div>
                {group.versions.map((art) => {
                  const active = art.id === activeArt?.id;
                  return (
                    <button
                      key={art.id}
                      type="button"
                      onClick={() => setSelectedId(art.id)}
                      className="relative w-full rounded-xl border px-2.5 py-2 text-left transition-all"
                      style={{
                        backgroundColor: active ? "var(--accent-soft)" : "transparent",
                        borderColor: active ? "var(--accent-border)" : "transparent",
                      }}
                    >
                      {active && (
                        <span
                          className="absolute bottom-2 left-0 top-2 w-[3px] rounded-full"
                          style={{ backgroundColor: "var(--accent)" }}
                        />
                      )}
                      <div className="flex items-center justify-between gap-1 pl-1 font-mono text-[11px]">
                        <span
                          className="truncate font-medium"
                          style={{ color: active ? "var(--text-primary)" : "var(--text-secondary)" }}
                        >
                          {art.artifact_type}
                        </span>
                        <span
                          className="num-tabular shrink-0 rounded px-1 py-0.5 text-[10px] font-semibold"
                          style={{
                            backgroundColor: "var(--bg-elevated)",
                            color: "var(--accent-text)",
                          }}
                        >
                          v{art.version}
                        </span>
                      </div>
                      {art.summary && (
                        <p
                          className="mt-1 line-clamp-2 pl-1 text-[11px] leading-snug"
                          style={{ color: "var(--text-muted)" }}
                        >
                          {art.summary}
                        </p>
                      )}
                    </button>
                  );
                })}
              </div>
            ))}
          </div>

          {/* Right detail workspace */}
          <div className="surface-card flex min-w-0 flex-1 flex-col overflow-hidden rounded-2xl">
            {activeArt && (
              <>
                <div
                  className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-2.5"
                  style={{ borderColor: "var(--border-subtle)" }}
                >
                  <div className="flex min-w-0 items-center gap-2 font-mono text-xs">
                    <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                      {activeArt.node_id}
                    </span>
                    <span style={{ color: "var(--text-faint)" }}>/</span>
                    <span style={{ color: "var(--accent-text)" }}>{activeArt.artifact_type}</span>
                    <span
                      className="num-tabular rounded px-1.5 py-0.5 text-[10px] font-semibold"
                      style={{ backgroundColor: "var(--bg-elevated)", color: "var(--text-secondary)" }}
                    >
                      v{activeArt.version}
                    </span>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      disabled={scanning}
                      onClick={() => void handleRunComplianceScan()}
                      className="inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition-colors disabled:opacity-50"
                      style={{
                        backgroundColor: "var(--success-soft)",
                        borderColor: "var(--success-border)",
                        color: "var(--success-text)",
                      }}
                    >
                      {scanning ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <ShieldCheck className="h-3 w-3" />
                      )}
                      合规复检
                    </button>

                    <CopyButton text={activeJson} toastMessage="已复制产物 JSON" compact />
                    <button
                      type="button"
                      onClick={() => {
                        downloadTextFile(
                          `${activeArt.node_id}-${activeArt.artifact_type}-v${activeArt.version}.json`,
                          activeJson
                        );
                        toast.push("已导出 JSON 文件", "success");
                      }}
                      className="btn-ghost rounded-md p-1"
                      title="下载 JSON"
                      aria-label="下载 JSON"
                    >
                      <Download className="h-3.5 w-3.5" />
                    </button>

                    <div
                      className="surface-inset inline-flex rounded-lg p-0.5 text-[11px]"
                    >
                      <button
                        type="button"
                        onClick={() => setViewMode("structured")}
                        className="inline-flex items-center gap-1 rounded-md px-2 py-1 font-medium transition-colors"
                        style={{
                          backgroundColor: viewMode === "structured" ? "var(--bg-elevated)" : "transparent",
                          color: viewMode === "structured" ? "var(--text-primary)" : "var(--text-muted)",
                        }}
                      >
                        <Sparkles className="h-3 w-3" />
                        预览
                      </button>
                      {previousVersion && (
                        <button
                          type="button"
                          onClick={() => setViewMode("diff")}
                          className="inline-flex items-center gap-1 rounded-md px-2 py-1 font-medium transition-colors"
                          style={{
                            backgroundColor: viewMode === "diff" ? "var(--bg-elevated)" : "transparent",
                            color: viewMode === "diff" ? "var(--text-primary)" : "var(--text-muted)",
                          }}
                        >
                          <GitCompare className="h-3 w-3" />
                          v{previousVersion.version}→v{activeArt.version}
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => setViewMode("raw")}
                        className="inline-flex items-center gap-1 rounded-md px-2 py-1 font-medium transition-colors"
                        style={{
                          backgroundColor: viewMode === "raw" ? "var(--bg-elevated)" : "transparent",
                          color: viewMode === "raw" ? "var(--text-primary)" : "var(--text-muted)",
                        }}
                      >
                        <FileCode2 className="h-3 w-3" />
                        JSON
                      </button>
                    </div>
                  </div>
                </div>

                {/* Clicked violation explanation toast-bar */}
                {inspectedViolation && (
                  <div
                    className="flex items-start justify-between gap-3 border-b px-4 py-2.5 text-xs"
                    style={{
                      backgroundColor:
                        inspectedViolation.severity === "high"
                          ? "var(--danger-soft)"
                          : "var(--warn-soft)",
                      borderColor:
                        inspectedViolation.severity === "high"
                          ? "var(--danger-border)"
                          : "var(--warn-border)",
                    }}
                  >
                    <div className="space-y-0.5">
                      <div className="font-mono font-semibold" style={{ color: inspectedViolation.severity === "high" ? "var(--danger-text)" : "var(--warn-text)" }}>
                        [{inspectedViolation.rule}] 命中「{inspectedViolation.matched_text}」
                      </div>
                      <p style={{ color: "var(--text-primary)" }}>{inspectedViolation.detail}</p>
                      <p style={{ color: "var(--success-text)" }}>建议：{inspectedViolation.suggestion}</p>
                    </div>
                    <button
                      type="button"
                      onClick={() => setInspectedViolation(null)}
                      className="btn-ghost rounded p-1"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                )}

                <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
                  {/* Live compliance rescan result */}
                  {scanResult && (
                    <div
                      className="animate-fade-up flex items-start gap-3 rounded-xl border p-3"
                      style={{
                        backgroundColor: scanResult.passed ? "var(--success-soft)" : "var(--danger-soft)",
                        borderColor: scanResult.passed ? "var(--success-border)" : "var(--danger-border)",
                      }}
                    >
                      <ScoreRing score={scanResult.score} size={50} strokeWidth={4} />
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex flex-wrap items-center justify-between gap-2 font-semibold">
                          <span
                            className="inline-flex items-center gap-1.5"
                            style={{ color: scanResult.passed ? "var(--success-text)" : "var(--danger-text)" }}
                          >
                            {scanResult.passed ? (
                              <CheckCircle2 className="h-4 w-4" />
                            ) : (
                              <AlertTriangle className="h-4 w-4" />
                            )}
                            {scanResult.summary}
                          </span>
                          <span className="font-mono text-[11px]" style={{ color: "var(--text-secondary)" }}>
                            {scanResult.recommended_verdict}
                          </span>
                        </div>
                        {scanResult.violations.length > 0 && (
                          <ul className="space-y-1 pt-1 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                            {scanResult.violations.map((v, idx) => (
                              <li key={idx}>
                                <span className="font-mono font-semibold">[{v.rule}]</span>{" "}
                                命中「{v.matched_text}」— {v.suggestion}
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    </div>
                  )}

                  {viewMode === "diff" && previousVersion && diffResult ? (
                    <div className="surface-inset overflow-hidden rounded-xl font-mono text-[11px]">
                      <div
                        className="flex flex-wrap items-center justify-between gap-2 border-b px-3 py-2"
                        style={{ borderColor: "var(--border-subtle)" }}
                      >
                        <div className="flex items-center gap-2" style={{ color: "var(--text-secondary)" }}>
                          <span>
                            v{previousVersion.version} → v{activeArt.version}
                          </span>
                          <span className="num-tabular font-semibold" style={{ color: "var(--success-text)" }}>
                            +{diffResult.added}
                          </span>
                          <span className="num-tabular font-semibold" style={{ color: "var(--danger-text)" }}>
                            −{diffResult.removed}
                          </span>
                        </div>
                        <button
                          type="button"
                          onClick={() => setCollapseDiff((v) => !v)}
                          className="btn-secondary rounded-md px-2 py-0.5 text-[10px]"
                        >
                          {collapseDiff ? "展开全部行" : "仅看变更 (±3 行)"}
                        </button>
                      </div>
                      <div className="max-h-[60vh] overflow-auto">
                        {displayedDiffRows.map((row, idx) => {
                          if (row.type === "hunk") {
                            return (
                              <div
                                key={idx}
                                className="px-3 py-1.5 text-center text-[10px]"
                                style={{
                                  backgroundColor: "var(--bg-elevated)",
                                  color: "var(--text-muted)",
                                }}
                              >
                                {row.line}
                              </div>
                            );
                          }
                          const isAdd = row.type === "add";
                          const isDel = row.type === "del";
                          return (
                            <div
                              key={idx}
                              className="flex items-start px-2 py-0.5 leading-relaxed"
                              style={{
                                backgroundColor: isAdd
                                  ? "var(--success-soft)"
                                  : isDel
                                    ? "var(--danger-soft)"
                                    : "transparent",
                                color: isAdd
                                  ? "var(--success-text)"
                                  : isDel
                                    ? "var(--danger-text)"
                                    : "var(--text-secondary)",
                              }}
                            >
                              <span
                                className="num-tabular w-9 shrink-0 select-none pr-2 text-right opacity-50"
                              >
                                {row.oldNum ?? ""}
                              </span>
                              <span
                                className="num-tabular w-9 shrink-0 select-none pr-2 text-right opacity-50"
                              >
                                {row.newNum ?? ""}
                              </span>
                              <span className="w-4 shrink-0 select-none font-semibold">
                                {isAdd ? "+" : isDel ? "−" : " "}
                              </span>
                              <span className="min-w-0 flex-1 whitespace-pre-wrap break-all">
                                {row.line}
                              </span>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  ) : viewMode === "raw" ? (
                    <pre
                      className="surface-inset overflow-x-auto whitespace-pre-wrap break-words rounded-xl p-4 font-mono text-[11px] leading-relaxed"
                      style={{ color: "var(--text-primary)" }}
                    >
                      {activeJson}
                    </pre>
                  ) : creativePack ? (
                    <div className="space-y-4">
                      {creativePack.campaign_theme && (
                        <div
                          className="border-b pb-3"
                          style={{ borderColor: "var(--border-subtle)" }}
                        >
                          <div
                            className="text-[10px] font-semibold uppercase tracking-wider"
                            style={{ color: "var(--text-muted)" }}
                          >
                            创意主题
                          </div>
                          <h3
                            className="mt-1 text-base font-semibold tracking-tight"
                            style={{ color: "var(--text-primary)" }}
                          >
                            {creativePack.campaign_theme}
                          </h3>
                          {creativePack.summary && (
                            <p
                              className="mt-1.5 leading-relaxed"
                              style={{ color: "var(--text-secondary)" }}
                            >
                              {creativePack.summary}
                            </p>
                          )}
                        </div>
                      )}

                      {/* Channel-styled editorial preview cards */}
                      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                        {creativePack.creatives.map((unit, idx) => {
                          const badgeStyle = channelBadgeStyle(unit.channel);
                          const copyText = formatCreativeAsText(unit);
                          return (
                            <article
                              key={idx}
                              className="flex flex-col overflow-hidden rounded-2xl border transition-shadow hover:shadow-md"
                              style={{
                                backgroundColor: "var(--bg-inset)",
                                borderColor: "var(--border-default)",
                              }}
                            >
                              {/* Channel top bar */}
                              <div
                                className="flex items-center justify-between gap-2 border-b px-4 py-2.5"
                                style={{
                                  backgroundColor: "var(--bg-elevated)",
                                  borderColor: "var(--border-subtle)",
                                }}
                              >
                                <div className="flex items-center gap-2">
                                  <span
                                    className="rounded-full border px-2.5 py-0.5 text-[11px] font-semibold"
                                    style={badgeStyle}
                                  >
                                    {formatChannelLabel(unit.channel)}
                                  </span>
                                  {unit.evidence_refs && unit.evidence_refs.length > 0 && (
                                    <span
                                      className="font-mono text-[10px]"
                                      style={{ color: "var(--success-text)" }}
                                      title={`引用资质: ${unit.evidence_refs.join(", ")}`}
                                    >
                                      ✓ {unit.evidence_refs.length} 项资质
                                    </span>
                                  )}
                                </div>
                                <CopyButton
                                  text={copyText}
                                  label="复制文案"
                                  toastMessage={`已复制${formatChannelLabel(unit.channel)}创意`}
                                />
                              </div>

                              <div className="flex flex-1 flex-col gap-3 p-4">
                                {unit.headline && (
                                  <h4
                                    className="text-sm font-semibold leading-snug"
                                    style={{ color: "var(--text-primary)" }}
                                  >
                                    {highlightViolations(
                                      unit.headline,
                                      linkedAuditIssues,
                                      setInspectedViolation
                                    )}
                                  </h4>
                                )}

                                {unit.body && (
                                  <p
                                    className="whitespace-pre-wrap text-[13px] leading-relaxed"
                                    style={{ color: "var(--text-secondary)" }}
                                  >
                                    {highlightViolations(
                                      unit.body,
                                      linkedAuditIssues,
                                      setInspectedViolation
                                    )}
                                  </p>
                                )}

                                {unit.storyboard && unit.storyboard.length > 0 && (
                                  <div
                                    className="border-t pt-3"
                                    style={{ borderColor: "var(--border-subtle)" }}
                                  >
                                    <div
                                      className="mb-2 text-[10px] font-semibold uppercase tracking-wider"
                                      style={{ color: "var(--text-muted)" }}
                                    >
                                      分镜脚本文案
                                    </div>
                                    <ol className="space-y-1.5">
                                      {unit.storyboard.map((shot, sIdx) => (
                                        <li
                                          key={sIdx}
                                          className="flex items-start gap-2 text-xs leading-relaxed"
                                          style={{ color: "var(--text-secondary)" }}
                                        >
                                          <span
                                            className="num-tabular mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded font-mono text-[10px] font-semibold"
                                            style={{
                                              backgroundColor: "var(--bg-elevated)",
                                              color: "var(--text-muted)",
                                            }}
                                          >
                                            {sIdx + 1}
                                          </span>
                                          <span>
                                            {highlightViolations(
                                              shot,
                                              linkedAuditIssues,
                                              setInspectedViolation
                                            )}
                                          </span>
                                        </li>
                                      ))}
                                    </ol>
                                  </div>
                                )}

                                {unit.cta && (
                                  <div className="mt-auto pt-2">
                                    <span
                                      className="inline-flex items-center rounded-full border px-3 py-1 text-[11px] font-medium"
                                      style={{
                                        backgroundColor: "var(--accent-soft)",
                                        borderColor: "var(--accent-border)",
                                        color: "var(--accent-text)",
                                      }}
                                    >
                                      CTA ·{" "}
                                      {highlightViolations(
                                        unit.cta,
                                        linkedAuditIssues,
                                        setInspectedViolation
                                      )}
                                    </span>
                                  </div>
                                )}
                              </div>
                            </article>
                          );
                        })}
                      </div>
                    </div>
                  ) : complianceReport ? (
                    <div className="space-y-4">
                      <div
                        className="flex flex-wrap items-center gap-4 border-b pb-4"
                        style={{ borderColor: "var(--border-subtle)" }}
                      >
                        {complianceReport.score !== undefined && (
                          <ScoreRing score={complianceReport.score} size={64} strokeWidth={5} />
                        )}
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex items-center gap-2">
                            <span
                              className="font-mono text-sm font-bold"
                              style={{
                                color:
                                  complianceReport.verdict === "PASS"
                                    ? "var(--success-text)"
                                    : complianceReport.verdict === "REVISE"
                                      ? "var(--warn-text)"
                                      : "var(--danger-text)",
                              }}
                            >
                              审校结论：{complianceReport.verdict}
                            </span>
                          </div>
                          {complianceReport.summary && (
                            <p className="leading-relaxed" style={{ color: "var(--text-secondary)" }}>
                              {complianceReport.summary}
                            </p>
                          )}
                        </div>
                      </div>

                      {complianceReport.issues.length === 0 ? (
                        <div
                          className="flex items-center gap-2 rounded-xl border p-4"
                          style={{
                            backgroundColor: "var(--success-soft)",
                            borderColor: "var(--success-border)",
                            color: "var(--success-text)",
                          }}
                        >
                          <CheckCircle2 className="h-4 w-4 shrink-0" />
                          <span>未发现广告法、平台规范或品牌红线违规项。</span>
                        </div>
                      ) : (
                        <div className="divider-list">
                          {complianceReport.issues.map((iss, idx) => {
                            const isHigh = iss.severity === "high";
                            return (
                              <div key={idx} className="space-y-1 py-3 first:pt-0">
                                <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                                  <span
                                    className="rounded px-1.5 py-0.5 font-semibold"
                                    style={{
                                      backgroundColor: isHigh
                                        ? "var(--danger-soft)"
                                        : "var(--warn-soft)",
                                      color: isHigh ? "var(--danger-text)" : "var(--warn-text)",
                                    }}
                                  >
                                    {(iss.severity || "low").toUpperCase()}
                                  </span>
                                  <span
                                    className="font-semibold"
                                    style={{ color: "var(--text-primary)" }}
                                  >
                                    {iss.rule}
                                  </span>
                                  <span style={{ color: "var(--text-muted)" }}>
                                    @ {iss.location}
                                  </span>
                                </div>
                                {iss.matched_text && (
                                  <div style={{ color: "var(--danger-text)" }}>
                                    命中原文：「{iss.matched_text}」
                                  </div>
                                )}
                                {iss.detail && (
                                  <p style={{ color: "var(--text-secondary)" }}>{iss.detail}</p>
                                )}
                                {iss.suggestion && (
                                  <p style={{ color: "var(--success-text)" }}>
                                    建议：{iss.suggestion}
                                  </p>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  ) : (
                    <pre
                      className="surface-inset overflow-x-auto whitespace-pre-wrap break-words rounded-xl p-4 font-mono text-[11px] leading-relaxed"
                      style={{ color: "var(--text-primary)" }}
                    >
                      {activeJson}
                    </pre>
                  )}

                  {activeArt.citations && activeArt.citations.length > 0 && (
                    <div
                      className="border-t pt-3"
                      style={{ borderColor: "var(--border-subtle)" }}
                    >
                      <div
                        className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider"
                        style={{ color: "var(--text-muted)" }}
                      >
                        引用来源 ({activeArt.citations.length})
                      </div>
                      <ul
                        className="space-y-1 font-mono text-[11px]"
                        style={{ color: "var(--text-secondary)" }}
                      >
                        {activeArt.citations.map((c, idx) => (
                          <li key={idx} className="truncate">
                            · {c}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
