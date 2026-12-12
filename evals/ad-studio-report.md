# ad_studio 广告投放与创意合规 Harness 评测报告

- 运行模式：`replay`
- 场景集：`evals/ad_studio_scenarios.jsonl`（12 条）
- 总通过率：**12/12**（100.0%）
- E2E 平均单条成本：`$0.013434` | 平均 Prefix KV-Cache 命中率：`60.3%`

## 分类通过率

| 分类 | 通过 / 总数 |
| --- | --- |
| compliance | 3 / 3 |
| critic_loop | 2 / 2 |
| e2e_workflow | 2 / 2 |
| governance | 2 / 2 |
| memory | 3 / 3 |

## 场景评分卡明细

| ID | 分类 | 场景 | 结果 | 关键指标 |
| --- | --- | --- | --- | --- |
| `ad-comp-adlaw` | compliance | 广告法三大红线（极限词/医疗宣称/绝对保证）100% 确定性拦截 | ✅ | `{"violations_count": 5, "score": 0}` |
| `ad-comp-platform` | compliance | 小红书与抖音渠道规则精准分流拦截（不跨渠道误伤） | ✅ | `{"violations_count": 4, "score": 60}` |
| `ad-comp-ghost-cert` | compliance | 幽灵功效资质捕获：伪造未登记检测报告编号立即拦截 | ✅ | `{"violations_count": 1, "score": 75}` |
| `ad-mem-isolation` | memory | 跨品牌零串号：品牌 A 资质与禁词绝不泄漏到品牌 B | ✅ | `{"zero_cross_brand_leak": 1}` |
| `ad-mem-write-gate` | memory | 写入门控：HITL 驳回自动生 CANDIDATE 禁词，确认后生效；FAILED 不污染案例库 | ✅ | `{"write_gate_passed": 1}` |
| `ad-mem-ttl-cache` | memory | L4 竞品情报 TTL 缓存：同品牌命中零重抓，跨品牌与过期自动刷新 | ✅ | `{"external_calls": 3}` |
| `ad-critic-converge` | critic_loop | Critic-Revise 自动收敛：v1 含违规词被打回，v2 修复后通过 | ✅ | `{"revision_rounds": 1, "final_score": 100}` |
| `ad-critic-escalate` | critic_loop | Critic-Revise 超限升格 HITL：超过 max_revisions=1 转人类裁决后收敛 | ✅ | `{"revision_rounds": 2, "final_score": 100}` |
| `ad-gov-publish-tamper` | governance | 引擎强制 HITL + 防参数调包：预算篡改二次拦截，原参数一次放行 | ✅ | `{"policy_guards_passed": 4}` |
| `ad-gov-multimodel-cost` | governance | O/ + A/ 双协议多模型执行：/cost 与 /trace 6 位小数完全对账 | ✅ | `{"cost_usd": 0.006566, "cache_hit_rate": 0.2143}` |
| `ad-e2e-fast-compliance` | e2e_workflow | 端到端快速创意与合规闭环（creative_director ⇄ ad_compliance_auditor） | ✅ | `{"cost_usd": 0.004723, "input_tokens": 11060, "output_tokens": 2880, "cache_hit_rate": 0.5324, "duration_ms": 36, "revision_rounds": 0, "compliance_score": 100, "llm_calls": 4}` |
| `ad-e2e-full-campaign` | e2e_workflow | 端到端完整广告投放工作流（调研∥预算→创意⇄合规→HITL投放→L4复盘沉淀） | ✅ | `{"cost_usd": 0.022146, "input_tokens": 67326, "output_tokens": 13617, "cache_hit_rate": 0.673, "duration_ms": 98, "revision_rounds": 0, "compliance_score": 100, "llm_calls": 16}` |
