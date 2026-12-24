import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Scale,
  ShieldCheck,
  Swords,
  Trophy,
  XCircle,
} from "lucide-react";
import type { ArenaReport } from "../types/api";

interface Props {
  report: ArenaReport | null;
  loading?: boolean;
}

export function ArenaBracketPanel({ report, loading }: Props) {
  const [selectedGen, setSelectedGen] = useState<number>(0);

  if (loading) {
    return (
      <div className="surface-card flex h-full items-center justify-center rounded-2xl text-xs" style={{ color: "var(--text-muted)" }}>
        正在加载竞技场锦标赛战报…
      </div>
    );
  }

  if (!report) {
    return (
      <div className="surface-card flex h-full flex-col items-center justify-center gap-2 rounded-2xl p-6 text-center text-xs" style={{ color: "var(--text-muted)" }}>
        <Swords className="h-6 w-6 opacity-50" />
        <p>当前工作流没有竞技场 PK 战报。请先在「启动对抗进化竞技场」运行一场锦标赛。</p>
      </div>
    );
  }

  const activeGen =
    report.generations.find((g) => g.generation === selectedGen) ?? report.generations[0];

  return (
    <div className="flex h-full flex-col gap-3 overflow-y-auto pr-1">
      {/* Header banner with provenance & champion summary */}
      <div className="surface-card grid grid-cols-1 gap-3 rounded-2xl p-4 lg:grid-cols-3">
        <div className="lg:col-span-2">
          <div className="flex flex-wrap items-center gap-2">
            <span
              className="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
              style={{ backgroundColor: "var(--warn-soft)", color: "var(--warn-text)" }}
            >
              <Trophy className="h-3.5 w-3.5" />
              冠军：{report.champion.node_id}
            </span>
            <span
              className="rounded-md px-2 py-0.5 font-mono text-[10px]"
              style={{ backgroundColor: "var(--accent-soft)", color: "var(--accent-text)" }}
            >
              执行后端：{report.execution_backend}
            </span>
            <span
              className="rounded-md px-2 py-0.5 font-mono text-[10px]"
              style={{
                backgroundColor:
                  report.objections_source_mode === "live_web"
                    ? "var(--success-soft)"
                    : "var(--bg-elevated)",
                color:
                  report.objections_source_mode === "live_web"
                    ? "var(--success-text)"
                    : "var(--text-secondary)",
              }}
            >
              吐槽来源：{report.objections_source_mode}
            </span>
            {report.guardrail_demo_blocked && (
              <span
                className="inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[10px] font-semibold"
                style={{ backgroundColor: "var(--success-soft)", color: "var(--success-text)" }}
              >
                <ShieldCheck className="h-3 w-3" />
                绕过门禁尝试已被引擎拦截
              </span>
            )}
          </div>
          <p className="mt-2 text-xs leading-relaxed" style={{ color: "var(--text-primary)" }}>
            {report.champion.plain_text}
          </p>
          <p className="mt-1.5 text-[11px]" style={{ color: "var(--text-muted)" }}>
            {report.objections_note}
          </p>
        </div>

        <div
          className="grid grid-cols-2 gap-2 rounded-xl border p-3 font-mono text-xs"
          style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-elevated)" }}
        >
          <div>
            <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>有效总分</div>
            <div className="mt-0.5 text-base font-bold" style={{ color: "var(--text-primary)" }}>
              {report.champion.effective_rating.toFixed(1)}
            </div>
          </div>
          <div>
            <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>最终合规</div>
            <div
              className="mt-0.5 text-base font-bold"
              style={{ color: report.final_compliance.passed ? "var(--success-text)" : "var(--danger-text)" }}
            >
              {report.final_compliance.passed ? "PASS" : "FAIL"} ({report.final_compliance.score})
            </div>
          </div>
          <div>
            <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>进化通过</div>
            <div className="mt-0.5 text-sm font-semibold" style={{ color: "var(--accent-text)" }}>
              {report.evolutions.verified_count} 条
            </div>
          </div>
          <div>
            <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>早停收敛</div>
            <div className="mt-0.5 text-sm font-semibold" style={{ color: "var(--text-primary)" }}>
              {report.early_stopped ? "是" : "否（跑满）"}
            </div>
          </div>
        </div>
      </div>

      {/* Generation selector */}
      <div className="flex flex-wrap items-center gap-2">
        {report.generations.map((g) => {
          const active = g.generation === (activeGen?.generation ?? 0);
          return (
            <button
              key={g.generation}
              type="button"
              onClick={() => setSelectedGen(g.generation)}
              className={active ? "btn-primary rounded-xl px-3 py-1.5 text-xs font-semibold" : "btn-secondary rounded-xl px-3 py-1.5 text-xs font-medium"}
            >
              第 {g.generation} 代 · 多样性 {(g.diversity_score * 100).toFixed(0)}% · 一致率{" "}
              {(g.position_consistency_rate * 100).toFixed(0)}%
            </button>
          );
        })}
      </div>

      {/* Contestant bracket cards */}
      {activeGen && (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {activeGen.contestants.map((c) => {
            const isChamp = c.outcome === "CHAMPION";
            const isElim = c.outcome === "ELIMINATED";
            return (
              <div
                key={c.node_id}
                className="surface-card rounded-2xl p-3.5"
                style={{
                  borderColor: isChamp
                    ? "var(--warn-border)"
                    : isElim
                      ? "var(--border-subtle)"
                      : "var(--success-border)",
                  opacity: isElim ? 0.8 : 1,
                }}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <span className="font-mono text-xs font-semibold" style={{ color: "var(--text-primary)" }}>
                      {c.node_id}
                    </span>
                    <span className="ml-2 text-[10px]" style={{ color: "var(--text-muted)" }}>
                      {c.archetype}
                    </span>
                  </div>
                  <span
                    className="rounded-full px-2 py-0.5 text-[10px] font-semibold"
                    style={{
                      backgroundColor: isChamp
                        ? "var(--warn-soft)"
                        : isElim
                          ? "var(--danger-soft)"
                          : "var(--success-soft)",
                      color: isChamp
                        ? "var(--warn-text)"
                        : isElim
                          ? "var(--danger-text)"
                          : "var(--success-text)",
                    }}
                  >
                    {isChamp ? "冠军" : isElim ? "淘汰" : "晋级"}
                  </span>
                </div>

                <p className="mt-2 line-clamp-3 text-xs leading-relaxed" style={{ color: "var(--text-secondary)" }}>
                  {c.plain_text}
                </p>

                <div className="mt-3 grid grid-cols-4 gap-1.5 rounded-xl p-2 font-mono text-[10px]" style={{ backgroundColor: "var(--bg-elevated)" }}>
                  <div>
                    <div style={{ color: "var(--text-muted)" }}>Elo</div>
                    <div className="font-semibold" style={{ color: "var(--text-primary)" }}>{c.elo_rating.toFixed(1)}</div>
                  </div>
                  <div>
                    <div style={{ color: "var(--text-muted)" }}>疲劳扣分</div>
                    <div className="font-semibold" style={{ color: "var(--warn-text)" }}>-{c.elo_penalty.toFixed(1)}</div>
                  </div>
                  <div>
                    <div style={{ color: "var(--text-muted)" }}>合规/红队</div>
                    <div className="font-semibold" style={{ color: c.compliance_passed ? "var(--success-text)" : "var(--danger-text)" }}>
                      -{(c.compliance_penalty + c.red_team_penalty).toFixed(0)}
                    </div>
                  </div>
                  <div>
                    <div style={{ color: "var(--text-muted)" }}>有效分</div>
                    <div className="font-bold" style={{ color: "var(--accent-text)" }}>{c.effective_rating.toFixed(1)}</div>
                  </div>
                </div>

                {c.red_team_hits.length > 0 && (
                  <div className="mt-2 space-y-1">
                    {c.red_team_hits.slice(0, 2).map((hit, idx) => (
                      <div
                        key={idx}
                        className="flex items-start gap-1.5 rounded-lg px-2 py-1 text-[10px]"
                        style={{ backgroundColor: "var(--danger-soft)", color: "var(--danger-text)" }}
                      >
                        <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                        <span>{hit.message}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Pairwise blind swap PK matrix */}
      {activeGen && (
        <div className="surface-card overflow-hidden rounded-2xl">
          <div
            className="flex items-center justify-between border-b px-4 py-2.5 text-xs font-semibold"
            style={{ borderColor: "var(--border-subtle)", color: "var(--text-primary)" }}
          >
            <span className="inline-flex items-center gap-1.5">
              <Scale className="h-3.5 w-3.5" style={{ color: "var(--accent-text)" }} />
              第 {activeGen.generation} 代 · 隐名双向换位 PK 战报
            </span>
            <span className="font-mono text-[10px]" style={{ color: "var(--text-muted)" }}>
              位置偏差触发：{activeGen.position_bias_count} 次
            </span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead style={{ backgroundColor: "var(--bg-elevated)", color: "var(--text-muted)" }}>
                <tr>
                  <th className="px-3 py-2 font-medium">对阵（匿名 X vs Y）</th>
                  <th className="px-3 py-2 font-medium">正向 AB / 反向 BA</th>
                  <th className="px-3 py-2 font-medium">一致性</th>
                  <th className="px-3 py-2 font-medium">胜出方</th>
                  <th className="px-3 py-2 font-medium">判词</th>
                </tr>
              </thead>
              <tbody>
                {activeGen.matches.map((m, idx) => (
                  <tr key={idx} className="border-t" style={{ borderColor: "var(--border-subtle)" }}>
                    <td className="px-3 py-2 font-mono text-[11px]" style={{ color: "var(--text-primary)" }}>
                      {m.id_a} vs {m.id_b}
                    </td>
                    <td className="px-3 py-2 font-mono text-[11px]" style={{ color: "var(--text-secondary)" }}>
                      {m.forward_winner_slot} / {m.reverse_winner_slot}
                    </td>
                    <td className="px-3 py-2">
                      {m.consistent ? (
                        <span className="inline-flex items-center gap-1 text-[11px]" style={{ color: "var(--success-text)" }}>
                          <CheckCircle2 className="h-3.5 w-3.5" /> 一致
                        </span>
                      ) : (
                        <span className="inline-flex items-center gap-1 text-[11px]" style={{ color: "var(--warn-text)" }}>
                          <XCircle className="h-3.5 w-3.5" /> 位置偏差平局
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2 font-mono text-[11px] font-semibold" style={{ color: "var(--accent-text)" }}>
                      {m.resolved_winner}
                    </td>
                    <td className="px-3 py-2 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                      {m.rationale_forward}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
