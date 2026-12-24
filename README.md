# Agent Platform —— 多 Agent 编排引擎与 `ad_studio` 广告投放合规工作台

> 不用 LangGraph / AutoGen，从零手写生产级多 Agent Harness：双协议 LLM 网关（OpenAI `O/` + Anthropic `A/`）、DAG + Critic–Revise 编排、L1～L4 四层记忆、引擎级策略门与合规硬门禁、以及面向垂直业务的 **`ad_studio`（广告投放策划与创意合规工作台）**。
> 目标不是"跑通一个 demo"，而是把每一层的**为什么**都踩明白：为什么这样设计、换一种做法会付出什么代价、出了问题怎么定位。

[![CI](https://github.com/star-chase/agent-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/star-chase/agent-platform/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.12%2B-3776ab)](requirements.txt)
[![Tests](https://img.shields.io/badge/tests-381%20passed-2ea043)](tests)
[![Evals](https://img.shields.io/badge/evals-39%20scenarios%20%2B%20Upworthy%20150%20pairs-7c3aed)](evals)

---

## 1. 它是什么

它既保留了可插拔的通用多 Agent DAG 编排内核（`general` 领域），又打穿了一个完整的商业垂直场景 —— **`ad_studio` 广告投放策划与创意合规工作台**：

```
「为露米敏感肌神经酰胺修护精华制定双11小红书+抖音整合投放全案（brand_lumi，预算 ¥50000）」
        │
        ▼
  Playbook SOP（零规划开销）或领域感知 Planner 拆解
        │
        ├──► market_intel（DeepSeek 实网检索/抓取 + L4 7天 TTL 缓存）──┐
        └──► media_strategist（确定性预算拆分 & ROAS 测算模型）────────┤
                                                                       ▼
                                                        creative_director（读 L2 黑板 + L3 品牌资产）
                                                                       │  ▲
                                                                       ▼  │ Critic–Revise（≤2 轮，超限转 HITL）
                                                      ad_compliance_auditor（广告法/渠道/品牌红线 + 引擎硬兜底）
                                                                       │
                                                                       ▼  [静态 HITL + 引擎强制 HITL + 防参数调包]
                                                        campaign_publisher（沙箱/Webhook 投放回执）
                                                                       │
                                                                       ▼
                                                       L4 复盘沉淀（COMPLETED 案例入库 / HITL 驳回生 CANDIDATE 禁词）
```

- **真实联网检索与抓取**：通过 DeepSeek 官方 REST 工具端点（`deepseek_web_search` / `deepseek_web_fetch`）接入实网竞品与趋势检索，并结合 L4 7 天 TTL 缓存避免重复抓取；旧版 `app/tools.py` 内的 4 条本地 `search` 数据继续保留给 `general` 离线测试与入门示例，确保零破坏。
- **双协议多模型 LLM 网关**：统一支持 OpenAI 兼容协议（`O/`）与 Anthropic Messages 协议（`A/`，含 `cache_control`、`thinking`、`tool_use/tool_result`），支持按角色/能力档位路由（`reasoning` / `balanced` / `fast`）、指数退避重试与多厂商自动降级。

**能回答的问题**（不是"能跑"，是"能说清楚、能控住"）：

| 问题 | 从哪看 / 靠什么保证 |
|---|---|
| 这条流水线总共花了多少钱？每个模型、规划/执行/压缩各花多少？ | `GET /workflows/{id}/cost`（含 `by_model` 与 KV-Cache 命中节省） |
| 哪一步最慢？慢在模型还是慢在工具？关键路径是哪条？ | `GET /workflows/{id}/trace`（6 位小数与 `/cost` 严格对账） |
| 上游产物太大怎么防截断、修订版本怎么对比？ | L2 共享黑板 `GET /workflows/{id}/artifacts` + `read_artifact(section)` + 前端 v1→v2 Diff |
| 如何防止模型吐出违法广告词、虚假资质或审校误放 `PASS`？ | `ad_compliance_check` 确定性引擎 + `DomainPack.verify_review_verdict` **引擎级合规硬门禁** |
| 跨品牌数据如何防止串号？错误记忆如何防止污染？ | L3/L4 严格 `brand_id` 隔离 + `CANDIDATE → ACTIVE` 人工写入门控 + API Key 租户隔离 |
| 危险外部动作（如真实投放）如何防止模型绕过审批或调包预算？ | `ToolRuntime` 单调策略钩子（`DENY > REQUIRE_APPROVAL > ALLOW`）+ 参数指纹一次性放行 |
| 任务中途崩了 / 烧钱失控怎么办？ | 全量落库 + Lease 心跳回收 + `resume()` 断点续跑 + **90% 预算闸门** |

---

## 1.5 新范式升级：动态 Actor 引擎与对抗进化广告竞技场

> 起因：[evals/compare-report.md](evals/compare-report.md) 的诚实基准显示，**通用静态 DAG 多 Agent 全面输给 Single-Agent**（质量 0.46–0.50 vs 1.00，Token 6–20×，延迟 6–9.6×）。与其掩盖，不如正面打造真正需要**上下文隔离、并发探索、对抗博弈与硬权限门禁**的新范式：

- **双轨动态 Actor / 图引擎（`app/actor/`）**：在保留旧静态 DAG [WorkflowScheduler](app/workflow_runner.py) 作为对照基准的同时，新增运行时动态图原语（`actor_spawn` / `actor_fork` / `actor_send` / `actor_read_inbox` / `actor_splice` / `actor_cancel`）与引擎级硬护栏（最大深度/节点数/并发/预算配额 + **受保护合规与 HITL 审批门禁不可删除、不可绕过、不可成环**）。所有拦截事件按单调 `seq` 写入 `actor_events` 供前端时间轴回放。
- **对抗进化广告竞技场（`app/arena/`）**：
  - **真实差评锚定红队**：通过 `ad_search_user_reviews` 抓取真实用户吐槽（无 Key 时显式标注 `offline_corpus`），定向向候选文案发 `objection` 质询；
  - **隐名双向换位 PK 裁判**：禁用注水绝对分，匿名化后同时测 `(A, B)` 与 `(B, A)` 抵消位置偏差（结论反转计入 `INCONSISTENT_TIE`）；在 `ThreadPoolExecutor` 中并发生成 4 选手与 6 组 PK 对阵，DB 写入留在主线程杜绝锁争用；
  - **看腻 / 同质化疲劳惩罚**：基于中英混合 Shingle Jaccard 相似度对重复套路与同代撞车扣分，淘汰末 2 位并杂交变异 + 引入野生探索者；
  - **双轨自进化 + 防退化回测门禁（`app/memory/evolution.py`）**：轨道 A 提炼赢家策略卡/避坑反例，轨道 B 把红队新增隐性风险编译为合规规则候选（`CANDIDATE`）；须通过 ReDoS 安全校验与**历史合规语料零误杀回测**后才标为 `VERIFIED`，人工审核 Diff 后一键转正或回滚。

### 实测数据（真实 `deepseek-flash` + 零成本 Cassette 回放）

1. **Upworthy 真实 A/B 盲评裁判校准**（Cornell Research Archive, CC BY 4.0，40 对 `p < 0.01` 显著标题对，[完整报告](evals/upworthy-calibration-report.md) / [Cassette](evals/cassettes/upworthy_judge.json)）：
   - 双向换位校准准确率：**60.00%**（vs 50.0% 随机基线，Wilson 95% CI `[44.60%, 73.65%]`）；
   - 双向位置一致率：**70.00%**（28/40）；**抓获 12 / 40（30%）次单边位置偏差反转**，强制拦截为平局后一致子集准确率升至 **64.29%**。
2. **三方同预算对照实验**（源品类 `brand_lumi` 护肤 + 留出集 `brand_vitalpeak` 功能性保健品 / `brand_sonicarc` 3C 降噪耳机，2 代 × 4 选手 + 实时 `deepseek_web_search` 抓差评，[完整报告](evals/compare-three-way-report.md) / [Cassette](evals/cassettes/three_way_arena.json)）：

| 架构 | 合规通过率 | 真实差评回应率 | 综合质量分 | 角度多样性 | 平均 Token | 总成本 (3 场景) | 平均耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Single-Agent | 100.0% | 33.3% | 0.500 | 0.000 | 4,383 | `$0.013717` | 38.0s |
| 旧静态 DAG（含合规返修） | 100.0% | 88.9% | 0.867 | 0.000 | 5,187 | `$0.014040` | 29.0s |
| **新动态 Actor Arena** | **100.0%** | **88.9%** | **0.933** | **0.902** | 63,225 | `$0.134648` | 88.1s |

> 诚实披露：简单串行任务仍优先 Single-Agent；竞技场在多冲突广告场景下以约 `9.6×` 成本与 `3×` 延迟换取更高综合分（留出集两品类均达 `1.000`）与 `0.902` 角度多样性（跨品类规则回测门禁 `PASS`，零误杀）。无 Key `--mode replay` 回放 `upworthy_judge.json` 实现 4 位小数完全一致；`three_way_arena.json` Token/成本/多样性完全一致，唯独实时 `deepseek_web_search` 未录进磁带导致无 Key 回放退回 `offline_corpus`（Arena 综合分 `0.933 → 0.950` 轻微漂移）。

```bash
# 零成本一键复现（无需 API Key）
python3 -m evals.upworthy_calibration --dataset evals/datasets/upworthy_ab_pairs.jsonl --mode replay --limit 40
python3 -m evals.compare_three_way --mode replay --generations 2 --population 4

# 或接上自己的 Key 重新拉取数据与录制 Cassette
python3 -m evals.fetch_upworthy --download --limit 150
DEEPSEEK_API_KEY=... DEEPSEEK_MODEL=deepseek-flash python3 -m evals.compare_three_way --mode record
```

- **工作台新视图**：打开 Web 工作台后，顶部支持切换 3 个高冲突品牌一键「启动竞技场」，并在 **动态 Actor 图（时间轴回放 + 护栏拦截日志）**、**竞技场 PK（代际晋级树 + 双向换位战报）**、**双轨进化（Before/After Diff + 回测门禁审批）** 三个视图中完整观察演进过程。

---

## 2. 快速开始

### 方式一：Docker Compose（推荐，PostgreSQL 16 + Redis 7 + 前端自动构建）

```bash
cp .env.docker.example .env.docker     # 填上 DEEPSEEK_API_KEY（如本机 6379 被占可设 REDIS_PORT=6380）
docker compose --env-file .env.docker up -d --build
# 想横向扩展 Worker 并行跑 DAG 分支：
docker compose --env-file .env.docker up -d --scale worker=3
```

打开 http://localhost:8000/ 使用广告工作台，http://localhost:8000/docs 查看完整 OpenAPI 文档。

> **一键体验 `ad_studio` 全链路**：在页面右上角点 **「品牌记忆 → 初始化露米演示档案」**（或调用 `POST /brands/demo-seed`），再点 **「新建 Workflow」** 选用「露米双11 完整投放全案」即可启动 5 节点闭环（到 `campaign_publisher` 时自动暂停等待人工签批）。

### 方式二：本地开发（SQLite，零外部数据库依赖）

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                   # 填 DEEPSEEK_API_KEY
redis-server &                          # 只有 Redis 是必需的

uvicorn app.main:app --port 8000        # 终端 1：API
python -m app.orchestrator              # 终端 2：编排
python -m app.worker                    # 终端 3：执行（可以起多个）
```

通过 API 直接提交一条 `ad_studio` 工作流或调用确定性合规快检：

```bash
# 1. 初始化品牌演示档案
curl -X POST localhost:8000/brands/demo-seed

# 2. 按 SOP Playbook 启动快速创意 + 广告法合规闭环
curl -X POST localhost:8000/workflows -H 'Content-Type: application/json' \
  -d '{
    "goal": "为露米敏感肌神经酰胺修护精华撰写双11小红书与抖音合规创意包",
    "domain": "ad_studio",
    "playbook_id": "ad_creative_compliance_fast",
    "budget_usd": 0.25,
    "context": {"brand_id": "brand_lumi", "budget_cny": 50000, "target_aov_cny": 299, "channels": ["xiaohongshu", "douyin"]}
  }'

# 3. 单独执行确定性广告法 + 品牌红线合规扫描
curl -X POST localhost:8000/compliance/check -H 'Content-Type: application/json' \
  -d '{"content": "全网第一根治敏感肌抗老神瓶", "brand_id": "brand_lumi", "channels": ["xiaohongshu"]}'
```

### 单元测试与双套评测集（全部离线可跑、已接入 CI）

```bash
python -m pytest tests/ -q                                                   # 372 passed（零网络/零外部依赖）
python -m evals.run_evals --check                                            # 24/24 原平台语义评测（evals/report.md）
python -m evals.run_evals --domain ad_studio --mode replay --check           # 12/12 ad_studio 离线回放（evals/ad-studio-report.md）
python -m evals.run_evals --domain ad_studio --mode live --record --check    # 真实 DeepSeek 端到端重录 Cassette 磁带
```

- **Cassette Record & Replay 混合回放**：`evals/cassettes/` 保存真实 DeepSeek + DeepSeek Web Search 端到端轨迹（零密钥落盘）；回放模式仅重放外部 LLM/搜索响应，本地合规引擎、预算模型、L3/L4 记忆隔离与引擎策略门 100% 真实运行（E2E 平均单条成本 `$0.013434`，平均 Prefix KV-Cache 命中率 **`60.3%`**）。
- Single-Agent vs Multi-Agent 同预算对照实验见 [`evals/compare-report.md`](evals/compare-report.md)；上下文截断回读、KV-Cache 前缀保护与 L1 压缩检查点见 `app/context_compaction.py` 与 `docs/harness-dsh.md`。

### 前端可视化工作台（React 19 + TypeScript + React Flow）

源码位于 `frontend/`，`Dockerfile` 采用 `node:22-slim → python:3.12-slim` **真双阶段构建**自动编译输出至 `web/`，由 FastAPI 同源托管在 `/`：

- **Domain / Playbook 新建面板 & 素材上传**：支持 `ad_studio` / `general` 领域切换、SOP Playbook 或动态 Planner 选择、品牌上下文配置（`brand_id` / 预算 / 客单价 / 渠道），支持上传 `.md/.txt/.json/.csv` 产品简报直挂黑板或沉淀至 L3 档案；
- **DAG 实时拓扑 & Critic–Revise 返修可视化**：分层展示 5 类 `ad_studio` 角色与通用角色、关键路径高亮、**虚线审校返修边**及实时 `node_revision_requested` SSE 横幅；
- **L2 黑板产物 & 合规高亮面板**：按节点浏览全部历史版本、切换 **`v1 → v2` 修订 Diff**、多渠道创意包内联高亮广告法/品牌违规原文、支持一键确定性复检与即席文案快检；
- **L3/L4 品牌记忆与写入门控面板**：按 `brand_id` 隔离管理品牌资产与生效规则，提供 **`CANDIDATE → ACTIVE`** 待审队列一键确认生效或归档遗忘；
- **HITL 审批队列 & 多模型 Trace 瀑布流**：实时签批高危动作、展示 `duration_ms` vs `llm_ms`、`by_model` 多模型分摊成本、Prefix KV-Cache 命中节省额与 90% 预算闸门；服务端启用 `API_AUTH_KEYS` 时自动呈现会话级 API Key 锁。

```bash
cd frontend
pnpm install
pnpm dev       # 本地热重载开发（Vite 自动代理全部 API/SSE 到 127.0.0.1:8000）
pnpm build     # 类型检查 + 编译输出到 ../web/
```

---

## 3. 架构

### 三个进程，各管一段

| 进程 | 职责 | 为什么单独一个进程 |
|---|---|---|
| **API**（`app/main.py`） | 收目标、调 Planner 规划、落库、推送原生异步 SSE，**不跑长循环** | 长循环会占满请求处理资源；SSE 走 `redis.asyncio` 零线程池占用 |
| **Orchestrator**（`app/orchestrator.py`） | 事件驱动唤醒（有界兜底轮询）推进 DAG、Lease/孤儿回收 | 需要"全局视角"，内置 **Redis `SET NX + Lua` 选主锁**支持多副本 Active-Standby 热备 |
| **Worker**（`app/worker.py`） | 原子 CAS 抢占 task、后台 Lease 心跳续约、同轮并发工具执行 | **无状态、可任意横向扩展**（`--scale worker=3`） |

### 状态机

```
Task:      PENDING ──► RUNNING ──► COMPLETED
              │           │
              │           ├──► FAILED ──► RUNNING      （节点级重试，最多 3 次）
              │           ├──► WAITING_APPROVAL ──► PENDING（批准）/ CANCELLED（拒绝）
              │           └──► BUDGET_EXCEEDED          （终态，**确定性失败，不重试**）
              └──► CANCELLED

Workflow:  PLANNING ──► RUNNING ──► COMPLETED / FAILED / CANCELLED
```

> 注意 `FAILED` **有出边**（能回到 RUNNING，重试要用），而 `BUDGET_EXCEEDED` 和
> `CANCELLED` 是终态 —— **状态的出边形状本身就是语义**：重试一次还是超支，
> 所以预算超支不该走重试。任一节点被标记 `CANCELLED` 后，调度器会将整条 workflow
> 置为 `CANCELLED`、一并取消剩余 `PENDING` 节点并向 SSE 发送 `workflow_finished` 收尾。
> 闸门停在预算的 90%，不是花满才停，规则见 4.6。

### 两类四层记忆架构（L1～L4）

| 分类 | 层级 | 落库载体 | 核心职责与防污染机制 |
|---|---|---|---|
| **短期记忆** | **L1 任务工作记忆** | `steps` + `tasks.compaction_checkpoint_json` | 单节点内完整工具轨迹、超长截断回读（`read_tool_output`）与配对安全压缩检查点持久化（`resume()` 后直接接续） |
| **短期记忆** | **L2 工作流共享黑板** | `artifacts`（按节点与类型自动递增版本号） | 用黑板指针清单 + `read_artifact(artifact_id, section)` 替代 2000 字暴力截断，支撑 Critic–Revise 多版本 Diff |
| **长期记忆** | **L3 品牌资产与合规规则** | `brand_memories` + `compliance_rules` | 按 `brand_id` 严格隔离，支持 `SUPERSEDED` 版本留痕与 `CANDIDATE → ACTIVE` 人工写入门控；稳定前缀注入保护 KV-Cache |
| **长期记忆** | **L4 情景复盘与竞品缓存** | `episodic_memories` | 仅 `COMPLETED` 工作流沉淀复盘案例（`FAILED` 绝不污染）；HITL 驳回抽取审批教训；竞品实网检索 7 天 TTL 自动过期刷新 |

### 目录

```
app/
  main.py              FastAPI 端点（含鉴权中间件、领域/Playbook/黑板/记忆/合规/素材上传接口）
  auth.py              可选 API Key 鉴权（恒定时间比对）与 brand_id 租户越权防护
  llm/                 O/ OpenAI + A/ Anthropic 双协议适配器、角色/档位路由、降级网关与 Cassette 录制回放
  domains/             可插拔 DomainPack 注册中心；内置 general 与 ad_studio（5 角色、5 工具、广告法合规引擎与引擎兜底钩子）
  memory/              L3/L4 长期记忆存储（中英混合检索/TTL/写入门控）与终态/审批记忆整合器
  artifacts.py         L2 版本化共享黑板存储与 read_artifact / write_artifact 工具
  playbooks.py         确定性行业 SOP Playbook 注册中心（支持混合规划）
  tool_runtime.py      统一工具契约、SideEffectLevel、单调 PreExecuteHook（引擎强制 HITL + 防参数调包）与非阻塞超时
  safe_math.py         基于 AST 白名单的安全计算器（彻底移除 eval）
  deepseek_tools.py    DeepSeek 官方联网搜索（/v1/tools/search）与网页抓取（/v1/tools/fetch）
  planner.py           目标 → DAG（领域感知动态规划 + Playbook 混合入口）
  dag.py               DAG 数据结构、祖先/后代追踪与拓扑校验
  scheduler.py         纯函数调度 + 黑板清单与 Critic 修订指令装配
  workflow_runner.py   调度器主循环（重试、受控 Critic–Revise 闭环、引擎级合规硬门禁、终态判定）
  orchestrator.py      编排进程（事件唤醒 + Active-Standby 选主 + 终态 L4 记忆整合）
  worker.py            队列消费循环（CAS 抢占 + Lease 心跳）
  worker_runtime.py    任务级装配：领域角色 + L3/L4 稳定前缀注入 + L2 自动归档
  agent_fc_persistent.py  Agent 循环（全位置 HITL、L1 压缩检查点、断点续跑）
  approvals.py / approval_submit.py  HITL 审批服务层（驳回自动提取审批教训与 CANDIDATE 禁词）
  cost.py / trace.py   多模型（by_model）token 计量、KV-Cache 折扣、关键路径与 90% 预算闸门
  db.py / migrate.py   SQLite / PostgreSQL 双方言适配（PG 无锁目录探测 + 咨询锁按需迁移 + 进程缓存）
  config.py            集中式配置（唯一读环境变量的地方）
```

工程配套：

```text
.github/workflows/ci.yml          单元测试 + 24 条平台评测 + 12 条 ad_studio 回放评测
evals/scenarios.jsonl             24 条通用平台语义评测集（离线）
evals/ad_studio_scenarios.jsonl   12 条 ad_studio 领域评测集（合规/记忆/审校闭环/治理/端到端）
evals/cassettes/                  真实 DeepSeek 录制的端到端回放磁带（零密钥）
frontend/                         React 19 + TypeScript + React Flow 广告合规与编排工作台源码
docs/demo/                        演示与故障注入素材（/cost、/trace、压测、故障注入、MCP）
app/mcp/                          MCP 客户端 / 桥接 / 本平台自己的 MCP server
```

---

## 4. 关键设计决策

### 4.1 为什么手写 Agent 循环，而不是用 LangGraph

| | 手写（本项目） | LangGraph |
|---|---|---|
| 循环 | `for iteration in range(max_iterations)` | 图上的节点 + 边 |
| 状态 | `steps` 表（每步一行） | checkpoint |
| 恢复 | `resume()` 从 `steps` 重建 messages | 从 checkpoint 恢复 |
| 代价 | 消息配对、单轮多个 tool_call（已升级同轮 `ThreadPoolExecutor` 并发执行 + `contextvars` 透传）、畸形 JSON fail-soft 容错、KV-Cache 静态工具前缀等细节要自己扛 | 框架兜底 |

**结论**：概念是一一对应的。手写一遍之后再看框架，能看出它在替你做什么、
以及它在哪些地方替你做了你不想被替的决定（比如"历史怎么存"）。

### 4.2 为什么 Planner 和 Executor 分成两阶段

1. **上下文隔离**：规划需要全局长视野，执行只需要局部信息，混在一起两边都做不好；
2. **并行**：DAG 一次规划，多个节点可以同时跑（压测见 5.1：1→3 worker 吞吐 3.0→7.9 条/分钟，2.6×）；
3. **局部重试**：一个节点失败只重跑那个节点，不用重跑整条链；
4. **可审批**：执行前能看到完整的执行计划，人类有机会说不。

### 4.3 为什么用 SSE 而不是 WebSocket

事件是**单向、只追加**的：服务端推、前端收，不需要客户端发言。
SSE 天然匹配这个形状 —— 纯 HTTP、自动重连、能过代理。
而且断线重连的语义很清晰：**先订阅、再取快照**，中间的增量由 Redis Pub/Sub 补齐
（先取快照再订阅会丢掉两者之间的窗口，这个 gap 是真实踩出来的）。
服务端已升级为原生 **`redis.asyncio` 异步订阅**（`await pubsub.get_message`，不再占用 FastAPI 线程池，消除高并发 SSE 线程耗尽瓶颈），前端通过 `EventSource.addEventListener` 显式监听全部具名事件。

### 4.4 幂等与故障恢复怎么保证

| 层 | 手段 |
|---|---|
| 数据层 | `UNIQUE (task_id, iteration)` —— 重复写同一步直接失败，不会产生两条 |
| 消费层 | Worker 入口执行**单语句原子 CAS 抢占**（`UPDATE tasks SET status='RUNNING', lease_owner=..., lease_expires_at=... WHERE id=? AND status='PENDING'`，校验 `rowcount == 1`），消除并发/重投 TOCTOU 竞态 |
| 租约层 | Worker 后台线程每 `TTL/3` 心跳续约；死节点在租约过期后秒级回收，活跃长任务绝不误杀 |
| 调度层 | "最新一次尝试说了算"（按 `rowid`/`seq` 排序）+ Redis `SET NX + Lua` Active-Standby 选主防多副本重复派发 |

### 4.5 节点级重试为什么这么难写对

一个节点重试会**新建一条 task 行**，于是同一个 `node_id` 可能同时存在
`FAILED`（第 1 次）和 `COMPLETED`（第 2 次）。如果按"扫描所有行、见到 FAILED 就记一笔"，
调度器会把**已经跑成功**的 workflow 判成失败。

所以：排序键必须严格等于插入顺序（SQLite 用 `rowid`，PG 用显式 `seq` 列），
分类时每个分支都要把另外两个集合清掉。

### 4.6 预算闸门为什么停在 90%

预算挂在整条 workflow 上（`workflows.budget_usd`）。`run()` 和 `resume()` 在每次 LLM 调用之前都走 `app/cost.py` 的 `check_budget`。

比较的是**已经落库的花费**（含 Planner 规划阶段 `workflows.planner_*_tokens`、执行阶段 `steps` 与上下文压缩摘要 `tasks.compaction_*_tokens`，并计入 DeepSeek/OpenAI Prefix KV-Cache 命中折扣），正在发出的这一次调用还不在账上。所以阈值收在名义预算的 90%（`BUDGET_GATE_RATIO = 0.9`）：

```text
gate_usd = round(budget_usd * 0.9, 6)
exceeded = spent_usd >= gate_usd
```

正好走到闸门也算超。超了就把该 task 写成 `BUDGET_EXCEEDED`，调度器放进 `fatal`，整条 workflow 判 `FAILED`，不走节点重试。

`GET /workflows/{id}/cost` 里的 `budget_usd` 仍是用户填的那个数，同时拆出 `planner_cost_usd`、`execution_cost_usd`、`compaction_cost_usd` 与 `cached_input_tokens` / `cache_hit_rate` / `cache_saved_usd`。`remaining_usd` 是名义预算减去已花，花到 90% 时它还可以是正数，所以闸门同时返回 `gate_usd`。

留 10% 只是余量，不是预测下一次要花多少。已花还在闸门之下时，这一笔仍会发出去，返回后账上可以超过名义预算。按历史单次花费做预估没有做。Planner 规划阶段（含重试）与 Compaction 摘要调用均已落账并进入 `workflow_cost()`，且 `/cost` 与 `/trace` 统一总价口径消除 6 位小数尾差。

---

## 5. 可观测性（三根支柱都落地了）

```jsonc
// Metrics：花了多少钱
GET /workflows/{id}/cost
{"input_tokens": 2992, "output_tokens": 816, "cost_usd": 0.001705, "budget_usd": 0.05}

// Tracing：时间花在哪一步
GET /workflows/{id}/trace
{"critical_path": ["beijing_pop", "compare_summary"], "critical_path_ms": 12427,
 "slowest_node": {"node_id": "shanghai_pop", "duration_ms": 7270, "llm_ms": 7175},
 "most_tokens_node": {"node_id": "beijing_pop", "input_tokens": 3459}}

// Logging：发生了什么（一行一个 JSON，grep 即用）
{"ts":"2026-10-01T08:15:30.572Z","level":"INFO","event":"step_saved",
 "logger":"app.agent_fc_persistent","task_id":"t-1","workflow_id":"wf-1",
 "iteration":1,"input_tokens":607,"output_tokens":88}
```

**`duration_ms` 和 `llm_ms` 分开报**：一个节点慢，可能是模型慢，也可能是工具慢。
只看一个数字永远说不清该优化哪里（实测某节点 7430ms 里 7363ms 是模型延迟）。

**上下文用 `contextvars` 而不是全局变量**：入口绑一次 `task_id`，
下面十几层函数的日志自动带上。全局 dict 在并发时会串号 ——
测试 `test_context_is_isolated_between_concurrent_tasks` 用 `asyncio.gather` +
`await asyncio.sleep(0)` 制造真实交错，把它变成可执行证明。

---

## 5.1 演示与故障注入（可复现证据）

三条素材都是真跑出来的（真实容器栈 + 真实模型调用），脚本在 `scripts/demo/`，产物在 `docs/demo/`：

| 素材 | 内容 | 复现 |
| --- | --- | --- |
| [`docs/demo/cost-trace.md`](docs/demo/cost-trace.md) | 一条 workflow 的 `/cost` 与 `/trace` 原始响应：6093 入 + 3407 出 token、$0.005393（预算 $0.05）；关键路径 12.9 s；最慢节点 7.5 s 里 7.4 s 是模型延迟 | `python3 scripts/demo/capture_cost_trace.py` |
| [`docs/demo/loadtest.md`](docs/demo/loadtest.md) | 6 条 workflow 并发：1 worker 119.8 s（3.0 条/分钟）→ 3 worker 45.7 s（7.9 条/分钟），吞吐 2.6×，成本几乎不变（$0.0318 → $0.0307） | `python3 scripts/demo/loadtest.py --label worker-1` |
| [`docs/demo/fault-injection.md`](docs/demo/fault-injection.md) | 故障注入三连：kill worker（63.6 s 回收 + 节点重试成功）、kill Redis（4 个 PENDING 搁浅 → 补偿重投 39.4 s 自愈）、极小预算（终态 FAILED、不重试） | `python3 scripts/demo/fault_injection.py --scenario all` |

> 这些脚本会花真实 API 额度：一条三节点 workflow 约 $0.005。

## 5.2 MCP：既能用外部工具，也能被别的 Agent 调用

MCP（Model Context Protocol）让"能力"变成标准接口。这里是双向的：

### 作为 MCP 客户端（消费外部工具）

配置 `MCP_SERVERS`（JSON 数组）后，平台启动时握手并把对方的 `tools/list` 注册进自己的工具表：

```json
[{"name": "rag", "command": ["python", "-m", "app.mcp.server"], "cwd": "/path/to/rag-agent",
  "env": {"MCP_USER_EMAIL": "demo@example.com", "MCP_DEFAULT_KB_ID": "1"},
  "timeout_seconds": 20, "allowed_tools": ["search_knowledge", "ask_knowledge"]}]
```

- 工具名加前缀 `mcp__<server>__<tool>`，在 `/trace` 里一眼看出"这一步是外部工具"；
- **fail-open**：某个 server 起不来只是少几个工具，平台照常启动；
- **fail-soft**：调用超时/业务失败返回错误文本（进 steps 表的 observation），不拖死 workflow；
  超时会 kill 子进程，下次调用自动重启；
- 实测记录见 [`docs/demo/mcp.md`](docs/demo/mcp.md)。

### 作为 MCP server（把平台能力暴露出去）

```bash
python -m app.mcp.server --list-tools   # 自检：打印工具 schema
python -m app.mcp.server                # stdio 服务
```

| 工具 | 说明 |
| --- | --- |
| `submit_workflow` | 提交一条 workflow（目标 + 可选预算） |
| `get_workflow` | 状态与最终产出 |
| `get_cost` | token / 美元 / 预算 |
| `get_trace` | 关键路径、最慢节点、节点尝试次数 |
| `list_pending_approvals` / `decide_approval` | 控制面，**默认不挂载**，需要 `MCP_ALLOW_CONTROL=1` |

工具通过 HTTP 调本机平台 API，不复制业务逻辑：`AGENT_PLATFORM_API`（默认 `http://localhost:8000`）、
`MCP_API_TIMEOUT`（默认 30s）；容器里 API 地址写 compose 服务名 `http://api:8000`。

协议层是手写的（`app/mcp/protocol.py`，与 rag-agent 侧同一份实现）：stdio 上用换行分隔的 JSON-RPC 2.0，
工具失败返回 `isError: true`，只有编解码/方法不存在/参数非法才走 JSON-RPC error。
一个实测踩到的坑值得记下来：**stdout 必须只跑协议** —— SQLAlchemy 的 `echo` 会把 SQL 打到 stdout，
所以两个 server 都在启动时做了 **fd 级 stdout 接管**（`dup` 协议流 + `os.dup2` 把 fd 1 指向 stderr）。

## 6. 数据库：SQLite 与 PostgreSQL 双方言

| 差异 | SQLite | PostgreSQL | 抹平方式 |
|---|---|---|---|
| 占位符 | `?` | `%s` | `_translate()` |
| 当前时间 | `datetime('now')` | `to_char(...)` | `_translate()` |
| 自增序号 | 隐式 `rowid` | 显式 `seq` 列 | `_translate()` 改写 |
| 迁移 DDL | `PRAGMA table_info` | `information_schema` 无锁探测 + 咨询锁按需迁移 + 进程缓存 | `ensure_schema()` 分方言 |

**业务 SQL 一行都不用改**，差异全部收在 `app/db.py` 里。
`DATABASE_URL` 设了就用 PG，否则用 SQLite 文件。

**为什么保留 SQLite**：372 项测试跑在临时 SQLite 上只要几秒、零外部依赖；PostgreSQL 侧支持可选 `psycopg_pool` 连接池复用。
"能换库"不等于"必须换库" —— 测试用 SQLite、生产用 PG 是最划算的组合。

---

## 7. 踩过的坑（每个都有回归测试）

| 坑 | 症状 | 教训 |
|---|---|---|
| **PG `ALTER TABLE IF NOT EXISTS` 表锁死锁** | 每次 HTTP 请求构造 Store 都跑 `ensure_schema()`，PG 即使列已存在也会加 `AccessExclusiveLock`，与 `workflow_cost()` 的 `JOIN tasks` 触发 AB-BA 死锁（API 500 + Worker 失败） | PG 侧先查无锁 `information_schema.columns` 并做进程级缓存，表列齐全时零 DDL、零表锁；确需迁移时再加 `pg_advisory_xact_lock`（30 路并发压测 30/30 通过） |
| **PG 参数化 `GROUP BY` 槽位不等** | `SELECT COALESCE(..., %s) ... GROUP BY COALESCE(..., %s)` 在 SQLite 通过，在 psycopg3 + PG 16 下报 `GroupingError` | 聚合分组避免重复绑定参数，改为无参 `COALESCE(..., '')` + `GROUP BY 1` 并在 Python 层回退默认值 |
| **LLM 审校前导文本/截断与误放 `PASS`** | 审校模型在 JSON 前加一句说明或因 `max_tokens` 截断，导致 `parse_review_verdict()` 返回 `None` 静默放行；或模型忽视规则误判 `PASS` | `extract_json_payload` 升级 `raw_decode` 对象抽取 + 截断 `verdict` 恢复，并在 `ad_studio` 加**引擎级确定性合规硬门禁**强行降级违规 `PASS` 为 `REVISE` |
| 单轮多个 tool_call | 一次响应返回 2-6 个 tool_call，若每条单独写 step 会撞 UNIQUE；若审批请求在下标 ≥1 或参数 JSON 畸形会漏审/崩任务 | 已升级全位置 fail-closed 审批拦截、畸形 JSON fail-soft 自纠与同轮并发工具执行 |
| 具名 SSE 被 `onmessage` 静默丢弃 | 后端发 `event: workflow_state/node_finished`，前端只绑 `es.onmessage` 导致实时事件全丢 | W3C 规范下具名 SSE 必须逐一 `addEventListener`，并补构建产物契约测试 |
| 中途动态挂工具击穿 KV-Cache | 截断后才往 `tools` 追加 `read_tool_output`，在上下文最肥一轮击穿前缀缓存 | 对标 Manus/Anthropic 改为第 0 轮静态挂载，并统计 `cached_input_tokens` 命中率 |
| 非原子抢占竞态（TOCTOU） | 先 `SELECT` 判 `PENDING` 再 `UPDATE`，孤儿重投或多 Worker 并发可重复执行 | Worker 改为单语句 CAS 抢占（`WHERE status='PENDING'` 判 `rowcount == 1`）+ Lease 心跳 |
| 加列漏读路径 | 加 `budget_usd` 列后端点 KeyError 500 | 加列只是第一步，**所有读路径**都要跟上 |
| 加状态漏快照 | 新状态没进某个白名单 → 合法状态没人处理 | 加状态要 grep 所有 `WHERE status IN (...)` |
| **配置散落** | API 写一个库、worker 读另一个库 → 任务提交 202 后永不执行、零报错 | 配置收成一处（`app/config.py`） |
| 时间戳格式不一致 | PG 返回 `...346574+00`，与 SQLite 混用相减 → TypeError | 方言差异要**逐字符**对齐 |
| 容器里读不了代码 | `PermissionError: /app/app/db.py` | `COPY` 的权限位来自构建上下文，要 `--chown` |
| 启动快照是空的 | 先打日志、后配日志 → 第一条进了 lastResort | 顺序：**先配置日志，再打日志** |
| **Redis 丢消息** | kill Redis 后，队列里的 task_id 全没了；任务还是 PENDING、node 又已在 dispatched 里 → 调度器不再派发，流水线永久停在 RUNNING（故障注入实测） | 队列只是投递层、状态才是事实来源：按 DB 补偿重投（`ORPHAN_TASK_RECOVERY_SECONDS`，默认关） |

---

## 8. 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | — | 默认必填（驱动 DeepSeek LLM 与官方联网搜索/抓取工具） |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com/v1` | DeepSeek O/ OpenAI 兼容端点 |
| `DEEPSEEK_ANTHROPIC_BASE_URL` | `https://api.deepseek.com/anthropic` | DeepSeek A/ Anthropic Messages 兼容端点 |
| `DEEPSEEK_MODEL` | `deepseek-v4-flash` | 默认模型 |
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` / `OPENAI_MODEL` | — / `https://api.openai.com/v1` / `gpt-4.1-mini` | 可选：接入 OpenAI O/ 协议路由 |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_BASE_URL` / `ANTHROPIC_MODEL` | — / `https://api.anthropic.com` / `claude-sonnet-4-5` | 可选：接入 Anthropic A/ 协议路由 |
| `LLM_DEFAULT_PROVIDER` | `deepseek` | 默认提供方：`deepseek` / `deepseek_anthropic` / `openai` / `anthropic` |
| `LLM_DEFAULT_MAX_TOKENS` | `4096` | 单轮生成 token 上限 |
| `LLM_ROLE_ROUTES` / `LLM_FALLBACK_ROUTES` | — | 可选 JSON：按角色/档位配置多模型路由与自动降级链 |
| `DATABASE_URL` | — | 设了就用 PostgreSQL（优先复用 `psycopg_pool`） |
| `DATABASE_PATH` | `agent.db` | 未设 `DATABASE_URL` 时的 SQLite 文件 |
| `REDIS_URL` | `redis://localhost:6379/0` | |
| `API_AUTH_KEYS` | 空（鉴权关闭） | 可选：逗号分隔管理员 Key 或 JSON 租户映射（按 `brand_id` 强隔离） |
| `MAX_MATERIAL_UPLOAD_BYTES` | `262144` | 素材/产品简报上传大小上限（字节） |
| `AD_PUBLISH_WEBHOOK_URL` | 空（走确定性沙箱回执） | 可选：配置后投放节点经 HITL 审批后推送真实外部 Webhook |
| `ORCHESTRATOR_POLL_INTERVAL` | `2` | 编排事件唤醒的有界兜底轮询间隔（秒） |
| `TASK_LEASE_SECONDS` | `60` | Worker 任务 Lease 租约时长（秒），后台每 `TTL/3` 心跳续约，过期即回收 |
| `STALE_TASK_MINUTES` | `15` | 无租约旧记录的兜底卡死回收阈值（分钟） |
| `ORPHAN_TASK_RECOVERY_SECONDS` | `0`（关闭） | 队列消息丢失后，超过这个秒数仍 `PENDING` 的任务会被补偿重投；补偿后推进 `updated_at`，避免每个 tick 重复投递 |
| `LOG_PATH` | 空（只写 stdout） | 设了同时写文件 |

配置由 `app/config.py` 统一定义，**类型错误在启动时就会失败**，不会拖到运行中。

---

## 9. 已知限制

- **规划彻底失败与纯文本自定义摘要器**：成功建行的 Planner 规划（含重试）、步骤执行与 Context Compaction 摘要调用（含 Prefix KV-Cache 命中折扣）均已纳入 `/cost`、`/trace` 与 90% 预算闸门；仅规划彻底失败抛 422（未建 workflow 行）时无持久化账本。注入自定义 `compaction_summarizer` 时，返回 `(summary, usage)` 或 LLM 响应对象会自动记入 `tasks.compaction_*_tokens`，仅返回纯 `str` 时因不含 token 用量无法自动记账。
- **预算闸门挡的是下一笔，挡不住正在发出的这一笔**。阈值是预算的 90%（见 4.6）；已花还低于闸门时，单次调用仍可能把账打过名义预算。没有按历史单次花费做预估。
- **`TEXT` 列尚未升级为 `TIMESTAMPTZ` / `JSONB`** —— 迁移先做到"两个方言都能跑"，类型升级是第二步（改动面在读写边界）。
- **编排器为 Active-Standby 主备模式**：已接入基于 Redis SET NX + Lua 续期的选主锁支持多副本热备自动切换，但同一时刻仍由单个 Leader 串行派发，暂不支持分片多活。
- **已支持可选 API Key 鉴权与 `brand_id` 租户隔离（`API_AUTH_KEYS`），但未内置 API 限流（Rate Limit）与完整 RBAC/OAuth 体系**；公网生产部署建议前置 Nginx/API Gateway 做限流与 TLS 终止。
- **真实联网检索请使用 `deepseek_web_search` / `deepseek_web_fetch` 或 `ad_search_competitor_intel`**：旧版 `search` 仍刻意保留北京 / 上海 / Python / Agent 四条本地数据，专供 `general` 领域离线回归测试使用。
