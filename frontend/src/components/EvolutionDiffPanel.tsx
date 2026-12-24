import { useCallback, useEffect, useState } from "react";
import {
  Archive,
  CheckCircle2,
  GitCompareArrows,
  ShieldCheck,
  Sparkles,
  XCircle,
} from "lucide-react";
import { archiveEvolution, listEvolutions, promoteEvolution } from "../api/client";
import type { MemoryEvolutionItem } from "../types/api";
import { useToast } from "./Toast";

interface Props {
  brandId?: string | null;
  refreshToken?: number;
}

export function EvolutionDiffPanel({ brandId, refreshToken }: Props) {
  const toast = useToast();
  const [items, setItems] = useState<MemoryEvolutionItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [trackFilter, setTrackFilter] = useState<string>("all");

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const data = await listEvolutions({
        brand_id: brandId || undefined,
        track: trackFilter === "all" ? undefined : trackFilter,
      });
      setItems(data);
    } catch {
      setItems([]);
    } finally {
      setLoading(false);
    }
  }, [brandId, trackFilter]);

  useEffect(() => {
    void reload();
  }, [reload, refreshToken]);

  const handlePromote = async (id: string) => {
    try {
      await promoteEvolution(id);
      toast.push("已批准转正并同步写入长期记忆/规则库", "success");
      await reload();
    } catch (err) {
      toast.push(err instanceof Error ? err.message : "转正失败", "error");
    }
  };

  const handleArchive = async (id: string) => {
    try {
      await archiveEvolution(id);
      toast.push("已回滚/归档该进化记录", "success");
      await reload();
    } catch (err) {
      toast.push(err instanceof Error ? err.message : "归档失败", "error");
    }
  };

  return (
    <div className="flex h-full flex-col gap-3 overflow-hidden">
      <div className="surface-card flex flex-wrap items-center justify-between gap-2 rounded-2xl px-4 py-3">
        <div className="flex items-center gap-2">
          <GitCompareArrows className="h-4 w-4" style={{ color: "var(--accent-text)" }} />
          <div>
            <div className="text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
              双轨自进化记忆 Diff & 防退化回测门禁
            </div>
            <div className="text-[11px]" style={{ color: "var(--text-muted)" }}>
              轨道 A：赢家策略卡/避坑反例 · 轨道 B：隐性风险 → 合规规则候选（需通过零误杀回测且经人工确认转正）
            </div>
          </div>
        </div>
        <div className="flex items-center gap-1.5">
          {[
            { id: "all", label: "全部" },
            { id: "strategy_card", label: "轨道 A 策略卡" },
            { id: "compliance_rule", label: "轨道 B 合规规则" },
          ].map((opt) => (
            <button
              key={opt.id}
              type="button"
              onClick={() => setTrackFilter(opt.id)}
              className={
                trackFilter === opt.id
                  ? "btn-primary rounded-lg px-2.5 py-1 text-[11px] font-medium"
                  : "btn-secondary rounded-lg px-2.5 py-1 text-[11px]"
              }
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>

      <div className="flex-1 space-y-3 overflow-y-auto pr-1">
        {loading ? (
          <div className="surface-card rounded-2xl p-6 text-center text-xs" style={{ color: "var(--text-muted)" }}>
            正在加载进化记录…
          </div>
        ) : items.length === 0 ? (
          <div className="surface-card flex flex-col items-center justify-center gap-2 rounded-2xl p-10 text-center text-xs" style={{ color: "var(--text-muted)" }}>
            <Sparkles className="h-6 w-6 opacity-50" />
            <p>暂无双轨进化候选。先运行一场「对抗进化竞技场」，系统会自动提炼并回测。</p>
          </div>
        ) : (
          items.map((item) => {
            const isTrackB = item.track === "compliance_rule";
            const gateOk = item.backtest?.gate_passed;
            const canPromote = item.status === "VERIFIED" || item.status === "CANDIDATE";
            return (
              <div key={item.id} className="surface-card rounded-2xl p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className="rounded-md px-2 py-0.5 text-[10px] font-semibold"
                      style={{
                        backgroundColor: isTrackB ? "var(--warn-soft)" : "var(--accent-soft)",
                        color: isTrackB ? "var(--warn-text)" : "var(--accent-text)",
                      }}
                    >
                      {isTrackB ? "轨道 B · 合规规则" : "轨道 A · 策略卡"}
                    </span>
                    <span className="text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
                      {item.title}
                    </span>
                    {item.brand_id && (
                      <span className="rounded px-1.5 py-0.5 font-mono text-[10px]" style={{ backgroundColor: "var(--bg-elevated)", color: "var(--text-muted)" }}>
                        {item.brand_id}
                      </span>
                    )}
                    <span
                      className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-mono text-[10px] font-semibold"
                      style={{
                        backgroundColor: gateOk ? "var(--success-soft)" : "var(--danger-soft)",
                        color: gateOk ? "var(--success-text)" : "var(--danger-text)",
                      }}
                    >
                      {gateOk ? <CheckCircle2 className="h-3 w-3" /> : <XCircle className="h-3 w-3" />}
                      回测门禁：{gateOk ? "PASS" : "REJECTED"}
                    </span>
                    <span className="rounded px-1.5 py-0.5 font-mono text-[10px]" style={{ backgroundColor: "var(--bg-elevated)", color: "var(--text-secondary)" }}>
                      {item.status}
                    </span>
                  </div>

                  <div className="flex items-center gap-1.5">
                    {canPromote && gateOk && (
                      <button
                        type="button"
                        onClick={() => void handlePromote(item.id)}
                        className="btn-primary inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-medium"
                      >
                        <ShieldCheck className="h-3.5 w-3.5" />
                        批准转正
                      </button>
                    )}
                    {item.status !== "ARCHIVED" && (
                      <button
                        type="button"
                        onClick={() => void handleArchive(item.id)}
                        className="btn-secondary inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px]"
                      >
                        <Archive className="h-3.5 w-3.5" />
                        回滚归档
                      </button>
                    )}
                  </div>
                </div>

                {/* Before / After diff */}
                <div className="mt-3 grid grid-cols-1 gap-2 md:grid-cols-2">
                  <div
                    className="rounded-xl border p-2.5 font-mono text-[11px]"
                    style={{ borderColor: "var(--danger-border)", backgroundColor: "var(--danger-soft)", color: "var(--danger-text)" }}
                  >
                    <div className="mb-1 text-[10px] font-semibold opacity-80">- 进化前（Before）</div>
                    <div className="whitespace-pre-wrap break-words">{item.diff?.before || "无"}</div>
                  </div>
                  <div
                    className="rounded-xl border p-2.5 font-mono text-[11px]"
                    style={{ borderColor: "var(--success-border)", backgroundColor: "var(--success-soft)", color: "var(--success-text)" }}
                  >
                    <div className="mb-1 text-[10px] font-semibold opacity-80">+ 进化后（After）</div>
                    <div className="whitespace-pre-wrap break-words">{item.diff?.after || "无"}</div>
                  </div>
                </div>

                {/* Backtest metrics */}
                <div
                  className="mt-2.5 flex flex-wrap items-center gap-3 rounded-xl px-3 py-1.5 font-mono text-[10px]"
                  style={{ backgroundColor: "var(--bg-elevated)", color: "var(--text-secondary)" }}
                >
                  <span>{item.backtest?.reason}</span>
                  {item.backtest?.regex_safe !== undefined && (
                    <span>正则安全：{item.backtest.regex_safe ? "OK" : "FAIL"}</span>
                  )}
                  {item.backtest?.new_catches !== undefined && (
                    <span>新增风险命中：{item.backtest.new_catches}</span>
                  )}
                  {item.backtest?.false_positive_delta !== undefined && (
                    <span>误杀增量：{item.backtest.false_positive_delta}</span>
                  )}
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
