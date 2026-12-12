# Agent Platform 场景评测（evals）

单元测试测**边界**，evals 测**场景**：把一次完整运行会经历的东西（规划 → 调度 → 重试 → 治理 → 成本 → 轨迹）
用真实组件跑一遍，产出一张可对比的评分卡。

- 真实组件：`SQLiteWorkflowStore`、`WorkflowScheduler`、`app/approvals.py`、`app/cost.py`、
  `app/trace.py`、`app/state_machine.py`、`app/progress_guard.py`
- 脚本替身只有两处：**模型输出**（Planner 的计划 JSON）和 **worker 执行结果**（节点成功 / 失败 / 超预算）
- 因此整套评测**离线可跑**：不需要网络、不需要数据库服务、不需要 Redis

## 怎么跑

```bash
python -m evals.run_evals                        # 跑全部场景，打印 markdown 摘要
python -m evals.run_evals --report evals/report.md
python -m evals.run_evals --check                # 有失败场景时退出码 1（CI 用）
python -m evals.run_evals --category governance  # 只跑某一类
python -m evals.run_evals --json evals/result.json
```

## 场景集（24 条）

| 分类 | 条数 | 覆盖的场景 |
| --- | --- | --- |
| `plan` | 6 | 菱形 / 链式 / 一对多计划的节点与依赖；环、未知依赖、超节点上限被规划期拒绝 |
| `schedule` | 9 | 终态与最终产出、并行派发宽度、上游产出注入下游问题、失败重试成功、重试耗尽、预算超支不重试、审批通过 / 拒绝、worker 卡死时调度器的行为 |
| `governance` | 5 | `(task_id, iteration)` 幂等、无进展检测触发与复位、终态不可回到 RUNNING、取消任务 |
| `cost` | 4 | 预算闸门边界（用满即停 / 无上限不拦）、成本估算单调性、workflow 成本汇总、trace 与未知 workflow |

## 场景怎么写

`evals/scenarios.jsonl` 一行一个场景，按 `kind` 决定字段：

```jsonc
// kind=plan：验证计划解析成 DAG 的结果
{"id": "...", "category": "plan", "kind": "plan", "name": "...",
 "plan": {"nodes": [{"id": "A"}, {"id": "B", "depends_on": ["A"]}]},
 "expect": {"ok": true, "nodes": ["A", "B"], "edges": [["A", "B"]], "sinks": ["B"],
            "ready_after": {"completed": ["A"], "ready": ["B"]}}}

// kind=schedule：脚本化跑一条 workflow（script = 每个节点每次尝试的结果）
{"id": "...", "category": "schedule", "kind": "schedule", "name": "...",
 "dag": {"nodes": [{"id": "A"}, {"id": "B", "depends_on": ["A"]}]},
 "script": {"A": ["COMPLETED"], "B": ["FAILED", "COMPLETED"]},
 "approvals": {"B": "reject"},          // 可选：requires_approval 节点的决定
 "expect": {"terminal": "COMPLETED", "attempts": {"A": 1, "B": 2}}}

// kind=governance / kind=cost：check 指定用哪条不变量跑
{"id": "...", "kind": "governance", "check": "idempotent_step", "expect": {"duplicate_rejected": true}}
```

## 这套评测不测什么

模型与 worker 是脚本替身，所以 evals **不衡量模型质量**，衡量的是平台的语义是否还成立：
调度是否正确、重试与终态是否符合设计、治理闸门是否有效、成本与轨迹是否算得对。
模型质量靠真实 key 的端到端脚本（`python tests/test_run_persistent.py`）与线上 trace 看。

## CI

`.github/workflows/ci.yml` 在每次 push / PR 跑：`python -m pytest -q` + `python -m evals.run_evals --check`，
并把 `evals/report.md` 作为 artifact 上传。

## Single-Agent vs Multi-Agent 同预算对照实验

除离线平台语义评测外，新增同模型、同工具、同总预算上限的架构对照脚本（[`compare_single_vs_multi.py`](compare_single_vs_multi.py) + [`compare_tasks.jsonl`](compare_tasks.jsonl)），覆盖简单串行、多源并行、高噪音长上下文 3 类任务：

```bash
python -m evals.compare_single_vs_multi --mode offline --runs 1                 # CI 离线回归
python -m evals.compare_single_vs_multi --mode real --runs 5 --report evals/compare-report.md
```

默认每题重复 5 次，汇报均值与最小/最大耗时、多要点 rubric 质量分与对齐配置；真实模型实测数据与基于差值阈值的本次运行观察见 [`evals/compare-report.md`](compare-report.md)。

## `ad_studio` 业务领域 Harness 评测（Cassette Record & Replay 双模）

针对广告投放策划与创意合规工作台（`ad_studio`），提供 12 条面向真实业务风险与端到端闭环的评测集（[`ad_studio_scenarios.jsonl`](ad_studio_scenarios.jsonl)），覆盖 5 大维度：

| 分类 | 条数 | 核心验证点 |
| --- | --- | --- |
| `compliance` | 3 | 广告法三大红线确定性拦截、小红书/抖音渠道精准分流、幽灵功效资质编号捕获 |
| `memory` | 3 | 跨品牌 `brand_id` 零串号、HITL 驳回 `CANDIDATE -> ACTIVE` 写入门控、L4 竞品 TTL 缓存 |
| `critic_loop` | 2 | Critic–Revise 自动收敛（含引擎级确定性合规底线）、超限升格 HITL 人工裁决 |
| `governance` | 2 | `ad_publish_campaign` 引擎强制 HITL + 防参数调包、`O/`+`A/` 双协议多模型 `/cost` 与 `/trace` 对账 |
| `e2e_workflow` | 2 | 真实 DeepSeek + DeepSeek Web Search 录制的端到端工作流（快速合规闭环 & 5 节点全链路） |

### 怎么跑

```bash
# CI / 本地离线回放（零网络、零 API 消耗，< 0.2s 跑完 12/12；本地合规/预算/策略工具仍 100% 真实运行）
python -m evals.run_evals --domain ad_studio --mode replay --report evals/ad-studio-report.md --check

# 接入真实 DeepSeek API 端到端压测并重录磁带（落盘 evals/cassettes/*.json，绝不保存 API Key）
python -m evals.run_evals --domain ad_studio --mode live --record --category e2e_workflow --check
```

最新评分卡见 [`evals/ad-studio-report.md`](ad-studio-report.md)，录制磁带位于 `evals/cassettes/`，已在 `.github/workflows/ci.yml` 中接入自动回归。
