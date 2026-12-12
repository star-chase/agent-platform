import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  FileCode2,
  GitCompare,
  Layers,
  Loader2,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { checkAdCompliance } from "../api/client";
import type {
  ArtifactRecord,
  ComplianceCheckResult,
  ComplianceViolation,
} from "../types/api";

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

/** 在文案中内联高亮命中的广告法/平台/品牌违规词 */
function highlightViolations(text: string, violations: ComplianceViolation[]): ReactNode {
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
    const cls =
      matched.severity === "high"
        ? "rounded bg-rose-500/25 px-1 text-rose-200 underline decoration-rose-400 decoration-wavy"
        : "rounded bg-amber-500/25 px-1 text-amber-200 underline decoration-amber-400 decoration-dotted";
    return (
      <mark key={idx} title={`${matched.rule}: ${matched.detail}`} className={cls}>
        {part}
      </mark>
    );
  });
}

function buildLineDiff(prevText: string, nextText: string): Array<{ type: "same" | "add" | "del"; line: string }> {
  const prevLines = prevText.split("\n");
  const nextLines = nextText.split("\n");
  const prevSet = new Set(prevLines);
  const nextSet = new Set(nextLines);
  const out: Array<{ type: "same" | "add" | "del"; line: string }> = [];

  for (const line of prevLines) {
    if (!nextSet.has(line)) {
      out.push({ type: "del", line });
    }
  }
  for (const line of nextLines) {
    if (!prevSet.has(line)) {
      out.push({ type: "add", line });
    } else {
      out.push({ type: "same", line });
    }
  }
  return out;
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

export function ArtifactsPanel({ artifacts, brandId, channels }: ArtifactsPanelProps) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<"structured" | "diff" | "raw">("structured");
  const [scanResult, setScanResult] = useState<ComplianceCheckResult | null>(null);
  const [scanning, setScanning] = useState(false);

  // 即时文案合规自检工具
  const [sandboxOpen, setSandboxOpen] = useState(false);
  const [sandboxCopy, setSandboxCopy] = useState("");
  const [sandboxResult, setSandboxResult] = useState<ComplianceCheckResult | null>(null);
  const [sandboxBusy, setSandboxBusy] = useState(false);

  // 按节点分组展示各版本产物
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
      // 默认选中创意包或最新一条产物
      const creative = [...artifacts].reverse().find((a) => a.artifact_type === "creative_pack");
      setSelectedId(creative?.id ?? artifacts[artifacts.length - 1].id);
    }
  }, [artifacts, selectedId]);

  useEffect(() => {
    setScanResult(null);
  }, [selectedId]);

  const activeArt = useMemo(
    () => artifacts.find((a) => a.id === selectedId) ?? null,
    [artifacts, selectedId]
  );

  // 同一节点上一版本（用于 v1 -> v2 Diff 对比）
  const previousVersion = useMemo(() => {
    if (!activeArt) return null;
    const sameNode = artifacts
      .filter((a) => a.node_id === activeArt.node_id && a.version < activeArt.version)
      .sort((a, b) => b.version - a.version);
    return sameNode[0] ?? null;
  }, [artifacts, activeArt]);

  // 自动关联该工作流最新合规审校报告中的违规清单用于内联高亮
  const linkedAuditIssues = useMemo<ComplianceViolation[]>(() => {
    if (scanResult) return scanResult.violations;
    const audit = [...artifacts]
      .reverse()
      .find((a) => a.artifact_type === "compliance_report" || a.node_id === "ad_compliance_auditor");
    const parsed = audit ? extractComplianceReport(audit.content) : null;
    return parsed?.issues ?? [];
  }, [artifacts, scanResult]);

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
    } finally {
      setSandboxBusy(false);
    }
  };

  const creativePack = activeArt ? extractCreativePack(activeArt.content) : null;
  const complianceReport = activeArt ? extractComplianceReport(activeArt.content) : null;

  return (
    <div className="flex h-full flex-col gap-3 overflow-hidden">
      {/* 顶部工具栏：即席文案合规自检折叠入口 */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-900/70 px-3.5 py-2.5">
        <div className="flex items-center gap-2 text-xs text-slate-300">
          <Layers className="h-4 w-4 text-indigo-400" />
          <span className="font-medium text-slate-100">L2 共享黑板产物</span>
          <span className="num-tabular font-mono text-slate-400">
            （共 {artifacts.length} 个版本 / {grouped.length} 个节点）
          </span>
        </div>
        <button
          type="button"
          onClick={() => setSandboxOpen((v) => !v)}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-200 transition-colors hover:border-indigo-400/60 hover:text-indigo-200"
        >
          <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
          {sandboxOpen ? "收起文案合规快检" : "即时文案合规快检"}
        </button>
      </div>

      {sandboxOpen && (
        <div className="space-y-2.5 rounded-xl border border-slate-800 bg-slate-900/80 p-3.5">
          <div className="flex items-center justify-between text-xs">
            <span className="font-medium text-slate-200">
              广告法 / 渠道 / 品牌红线确定性快检（brand_id: {brandId || "仅全局规则"}）
            </span>
            <button
              type="button"
              disabled={sandboxBusy || !sandboxCopy.trim()}
              onClick={handleSandboxCheck}
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1 text-xs font-medium text-white transition-colors hover:bg-emerald-500 disabled:opacity-50"
            >
              {sandboxBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ShieldCheck className="h-3.5 w-3.5" />}
              执行扫描
            </button>
          </div>
          <textarea
            rows={2}
            value={sandboxCopy}
            onChange={(e) => setSandboxCopy(e.target.value)}
            placeholder="粘贴任意待发布广告文案（如「全网第一根治敏感肌，闭眼冲抗老神瓶，加微信领优惠」）测试确定性拦截..."
            className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-400 focus:outline-none"
          />
          {sandboxResult && (
            <div className="space-y-2 border-t border-slate-800 pt-2.5 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className={sandboxResult.passed ? "font-medium text-emerald-300" : "font-medium text-rose-300"}>
                  {sandboxResult.summary}
                </span>
                <span className="num-tabular font-mono text-slate-300">
                  合规分 {sandboxResult.score}/100 · {sandboxResult.recommended_verdict}
                </span>
              </div>
              <div className="rounded-lg bg-slate-950 p-2.5 leading-relaxed text-slate-200">
                {highlightViolations(sandboxCopy, sandboxResult.violations)}
              </div>
              {sandboxResult.violations.length > 0 && (
                <ul className="space-y-1">
                  {sandboxResult.violations.map((v, i) => (
                    <li key={i} className="flex flex-wrap items-baseline gap-2 text-[11px] text-slate-300">
                      <span className={`font-mono font-semibold ${v.severity === "high" ? "text-rose-400" : "text-amber-300"}`}>
                        [{v.severity.toUpperCase()}] {v.rule}
                      </span>
                      <span className="text-rose-200">命中「{v.matched_text}」</span>
                      <span className="text-slate-400">建议：{v.suggestion}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}

      {artifacts.length === 0 ? (
        <div className="flex flex-1 flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/50 p-8 text-center text-sm text-slate-400">
          <Layers className="mb-2 h-8 w-8 text-slate-700" />
          <p className="font-medium text-slate-300">当前工作流尚无 L2 共享黑板产物</p>
          <p className="mt-1 text-xs text-slate-500">
            当节点完成并输出结构化 JSON（或调用 write_artifact / 上传简报）后，版本化产物会自动落盘并在此展示。
          </p>
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 gap-3 overflow-hidden">
          {/* 左侧产物版本目录 */}
          <div className="w-60 shrink-0 space-y-2 overflow-y-auto rounded-xl border border-slate-800 bg-slate-900/50 p-2.5">
            {grouped.map((group) => (
              <div key={group.nodeId} className="space-y-1">
                <div className="px-2 pt-1 font-mono text-[11px] font-semibold text-slate-400">
                  {group.nodeId}
                </div>
                {group.versions.map((art) => {
                  const active = art.id === activeArt?.id;
                  return (
                    <button
                      key={art.id}
                      type="button"
                      onClick={() => setSelectedId(art.id)}
                      className={`w-full rounded-lg border px-2.5 py-2 text-left transition-colors ${
                        active
                          ? "border-indigo-500/60 bg-indigo-500/15 text-slate-100"
                          : "border-transparent bg-slate-950/50 text-slate-300 hover:border-slate-700 hover:bg-slate-900"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-1 font-mono text-[11px]">
                        <span className="truncate">{art.artifact_type}</span>
                        <span className="num-tabular shrink-0 text-indigo-300">v{art.version}</span>
                      </div>
                      {art.summary && (
                        <p className="mt-1 line-clamp-2 text-[11px] text-slate-400">
                          {art.summary}
                        </p>
                      )}
                    </button>
                  );
                })}
              </div>
            ))}
          </div>

          {/* 右侧产物内容 + Diff + 合规高亮区 */}
          <div className="flex min-w-0 flex-1 flex-col overflow-hidden rounded-xl border border-slate-800 bg-slate-900/70">
            {activeArt && (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-2.5">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 font-mono text-xs">
                      <span className="font-semibold text-slate-100">{activeArt.node_id}</span>
                      <span className="text-slate-500">/</span>
                      <span className="text-indigo-300">{activeArt.artifact_type}</span>
                      <span className="num-tabular text-slate-400">v{activeArt.version}</span>
                      <span className="text-[11px] text-slate-500">{activeArt.id}</span>
                    </div>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={scanning}
                      onClick={handleRunComplianceScan}
                      className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-xs text-emerald-200 transition-colors hover:bg-emerald-500/20 disabled:opacity-50"
                    >
                      {scanning ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <ShieldCheck className="h-3.5 w-3.5" />
                      )}
                      确定性合规复检
                    </button>

                    <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-xs">
                      <button
                        type="button"
                        onClick={() => setViewMode("structured")}
                        className={`inline-flex items-center gap-1 rounded-md px-2 py-1 transition-colors ${
                          viewMode === "structured"
                            ? "bg-slate-800 text-slate-100"
                            : "text-slate-400 hover:text-slate-200"
                        }`}
                      >
                        <Sparkles className="h-3 w-3" />
                        结构视图
                      </button>
                      {previousVersion && (
                        <button
                          type="button"
                          onClick={() => setViewMode("diff")}
                          className={`inline-flex items-center gap-1 rounded-md px-2 py-1 transition-colors ${
                            viewMode === "diff"
                              ? "bg-slate-800 text-slate-100"
                              : "text-slate-400 hover:text-slate-200"
                          }`}
                        >
                          <GitCompare className="h-3 w-3" />
                          v{previousVersion.version}→v{activeArt.version} Diff
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => setViewMode("raw")}
                        className={`inline-flex items-center gap-1 rounded-md px-2 py-1 transition-colors ${
                          viewMode === "raw"
                            ? "bg-slate-800 text-slate-100"
                            : "text-slate-400 hover:text-slate-200"
                        }`}
                      >
                        <FileCode2 className="h-3 w-3" />
                        JSON
                      </button>
                    </div>
                  </div>
                </div>

                <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
                  {/* 确定性复检结果横幅 */}
                  {scanResult && (
                    <div
                      className={`rounded-lg border p-3 ${
                        scanResult.passed
                          ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
                          : "border-rose-500/40 bg-rose-500/10 text-rose-200"
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2 font-medium">
                        <span className="inline-flex items-center gap-1.5">
                          {scanResult.passed ? (
                            <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                          ) : (
                            <AlertTriangle className="h-4 w-4 text-rose-400" />
                          )}
                          {scanResult.summary}
                        </span>
                        <span className="num-tabular font-mono">
                          Score {scanResult.score}/100 ({scanResult.recommended_verdict})
                        </span>
                      </div>
                      {scanResult.violations.length > 0 && (
                        <ul className="mt-2 space-y-1 border-t border-rose-500/20 pt-2 text-[11px]">
                          {scanResult.violations.map((v, idx) => (
                            <li key={idx}>
                              <span className="font-mono font-semibold">[{v.rule}]</span>{" "}
                              <span className="text-slate-300">({v.location})</span> 命中「{v.matched_text}」— {v.suggestion}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  )}

                  {viewMode === "diff" && previousVersion ? (
                    <div className="space-y-1 rounded-lg border border-slate-800 bg-slate-950 p-3 font-mono text-[11px]">
                      <div className="mb-2 text-slate-400">
                        对比 {activeArt.node_id} v{previousVersion.version} ({previousVersion.id}) → v
                        {activeArt.version} ({activeArt.id})
                      </div>
                      {buildLineDiff(
                        JSON.stringify(previousVersion.content, null, 2),
                        JSON.stringify(activeArt.content, null, 2)
                      ).map((row, idx) => (
                        <div
                          key={idx}
                          className={`whitespace-pre-wrap break-all px-2 py-0.5 ${
                            row.type === "add"
                              ? "bg-emerald-500/15 text-emerald-200"
                              : row.type === "del"
                                ? "bg-rose-500/15 text-rose-200 line-through"
                                : "text-slate-400"
                          }`}
                        >
                          {row.type === "add" ? "+ " : row.type === "del" ? "- " : "  "}
                          {row.line}
                        </div>
                      ))}
                    </div>
                  ) : viewMode === "raw" ? (
                    <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-lg bg-slate-950 p-3 font-mono text-[11px] leading-relaxed text-slate-200">
                      {JSON.stringify(activeArt.content, null, 2)}
                    </pre>
                  ) : creativePack ? (
                    <div className="space-y-4">
                      {creativePack.campaign_theme && (
                        <div className="border-b border-slate-800 pb-3">
                          <h3 className="text-sm font-semibold text-slate-100">
                            {creativePack.campaign_theme}
                          </h3>
                          {creativePack.summary && (
                            <p className="mt-1 leading-relaxed text-slate-400">
                              {creativePack.summary}
                            </p>
                          )}
                        </div>
                      )}

                      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                        {creativePack.creatives.map((unit, idx) => (
                          <div
                            key={idx}
                            className="space-y-2.5 border-l-2 border-indigo-500/50 bg-slate-950/60 p-3.5"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-mono text-xs font-semibold text-indigo-300">
                                渠道：{unit.channel || `#${idx + 1}`}
                              </span>
                              {unit.evidence_refs && unit.evidence_refs.length > 0 && (
                                <span className="font-mono text-[11px] text-emerald-300">
                                  资质：{unit.evidence_refs.join(", ")}
                                </span>
                              )}
                            </div>

                            {unit.headline && (
                              <div>
                                <div className="text-[11px] text-slate-500">标题</div>
                                <div className="mt-0.5 text-sm font-medium text-slate-100">
                                  {highlightViolations(unit.headline, linkedAuditIssues)}
                                </div>
                              </div>
                            )}

                            {unit.body && (
                              <div>
                                <div className="text-[11px] text-slate-500">正文 / 口播</div>
                                <p className="mt-0.5 leading-relaxed text-slate-200">
                                  {highlightViolations(unit.body, linkedAuditIssues)}
                                </p>
                              </div>
                            )}

                            {unit.cta && (
                              <div>
                                <div className="text-[11px] text-slate-500">行动号召 (CTA)</div>
                                <p className="mt-0.5 text-slate-300">
                                  {highlightViolations(unit.cta, linkedAuditIssues)}
                                </p>
                              </div>
                            )}

                            {unit.storyboard && unit.storyboard.length > 0 && (
                              <div className="border-t border-slate-800/80 pt-2">
                                <div className="mb-1 text-[11px] text-slate-500">分镜脚本</div>
                                <ol className="list-decimal space-y-1 pl-4 text-slate-300">
                                  {unit.storyboard.map((shot, sIdx) => (
                                    <li key={sIdx}>
                                      {highlightViolations(shot, linkedAuditIssues)}
                                    </li>
                                  ))}
                                </ol>
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : complianceReport ? (
                    <div className="space-y-4">
                      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-3">
                        <div className="space-y-1">
                          <div className="flex items-center gap-2">
                            <span
                              className={`font-mono text-sm font-bold ${
                                complianceReport.verdict === "PASS"
                                  ? "text-emerald-300"
                                  : complianceReport.verdict === "REVISE"
                                    ? "text-amber-300"
                                    : "text-rose-300"
                              }`}
                            >
                              审校结论：{complianceReport.verdict}
                            </span>
                            {complianceReport.score !== undefined && (
                              <span className="num-tabular font-mono text-sm text-slate-200">
                                {complianceReport.score} / 100
                              </span>
                            )}
                          </div>
                          {complianceReport.summary && (
                            <p className="text-slate-300">{complianceReport.summary}</p>
                          )}
                        </div>
                      </div>

                      {complianceReport.issues.length === 0 ? (
                        <div className="flex items-center gap-2 text-emerald-300">
                          <CheckCircle2 className="h-4 w-4" />
                          <span>未发现广告法、平台规范或品牌红线违规项。</span>
                        </div>
                      ) : (
                        <div className="divide-y divide-slate-800/80">
                          {complianceReport.issues.map((iss, idx) => (
                            <div key={idx} className="space-y-1 py-2.5 first:pt-0">
                              <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                                <span
                                  className={`font-semibold ${
                                    iss.severity === "high"
                                      ? "text-rose-400"
                                      : iss.severity === "medium"
                                        ? "text-amber-300"
                                        : "text-slate-400"
                                  }`}
                                >
                                  [{(iss.severity || "low").toUpperCase()}]
                                </span>
                                <span className="text-slate-200">{iss.rule}</span>
                                <span className="text-slate-500">@ {iss.location}</span>
                              </div>
                              {iss.matched_text && (
                                <div className="text-rose-200">
                                  命中原文：「{iss.matched_text}」
                                </div>
                              )}
                              {iss.detail && <p className="text-slate-300">{iss.detail}</p>}
                              {iss.suggestion && (
                                <p className="text-emerald-300/90">修改建议：{iss.suggestion}</p>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ) : (
                    <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-lg bg-slate-950 p-3 font-mono text-[11px] leading-relaxed text-slate-200">
                      {JSON.stringify(activeArt.content, null, 2)}
                    </pre>
                  )}

                  {activeArt.citations && activeArt.citations.length > 0 && (
                    <div className="border-t border-slate-800 pt-3">
                      <div className="mb-1 text-[11px] font-medium text-slate-400">
                        引用来源 ({activeArt.citations.length})
                      </div>
                      <ul className="space-y-0.5 font-mono text-[11px] text-slate-400">
                        {activeArt.citations.map((c, idx) => (
                          <li key={idx} className="truncate">
                            {c}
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
