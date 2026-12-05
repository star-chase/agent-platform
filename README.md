# Agent Platform —— 一个手写的多 Agent 编排平台

> 不用 LangGraph / AutoGen，从零手写 Agent 循环、DAG 调度、持久化与断点续跑。
> 目标不是"跑通一个 demo"，而是把每一层的**为什么**都踩明白：为什么这样设计、
> 换一种做法会付出什么代价、出了问题怎么定位。

[![CI](https://github.com/star-chase/agent-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/star-chase/agent-platform/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.12%2B-3776ab)](requirements.txt)
[![Tests](https://img.shields.io/badge/tests-310%20passed-2ea043)](tests)
[![Evals](https://img.shields.io/badge/evals-24%20scenarios-7c3aed)](evals)

---

## 1. 它是什么

给它一句自然语言目标，它会：

```
「分别查一下北京和上海的人口，然后写一段对比总结」
        │
        ▼
   ┌─────────┐   拆解成 DAG
   │ Planner │ ──────────────────────────────┐
   └─────────┘                               │
        │                                    ▼
        │                        ┌───────────────────────┐
        │                        │  beijing_pop (并行)   │
        │                        │  shanghai_pop (并行)  │
        │                        └───────────┬───────────┘
        │                                    ▼
        │                        ┌───────────────────────┐
        │                        │   compare_summary     │
        │                        └───────────────────────┘
        ▼
   Redis 队列 → Worker（可横向扩展）→ Agent 循环（真实 LLM + 工具调用）
        │
        ▼
   每一步都落库：token / 成本 / 耗时 / 状态 —— 可查询、可恢复、可审计
```

模型调用是真的。内置 `search` 不是网页搜索：`app/tools.py` 里只有四条本地数据（北京、上海、Python、Agent），查询里包含这些词才命中，否则返回「未找到关于 '…' 的信息」。拿它去搜新闻，模型会连「AI」也落空，然后写成「检索通道不可用」——工具没挂，是词典里没有这些词。这条先留着，离线测试和上面的人口例子都靠它；真要上网，另加一个工具并放进角色的 `tools` 列表（见 `app/agent_profiles.py`），不要改这四条。

**能回答的问题**（不是"能跑"，是"能说清楚"）：

| 问题 | 从哪看 |
|---|---|
| 这条流水线总共花了多少钱？哪个节点最贵？ | `GET /workflows/{id}/cost` |
| 哪一步最慢？慢在模型还是慢在工具？关键路径是哪条？ | `GET /workflows/{id}/trace` |
| 这个任务到底经历了什么？ | `grep <task_id> *.log`（结构化 JSON 日志） |
| 任务中途崩了怎么办？ | 状态全落库，`resume()` 从断点续跑 |
| 危险动作怎么拦？ | HITL 人工审批（静态 + Agent 主动请求两种） |
| 烧钱怎么办？ | 四层防线：迭代上限 / 无进展检测 / 超时 / **预算闸门**（已落库花费达到预算的 90% 即停，见 4.6） |

---

## 2. 快速开始

### 方式一：Docker Compose（推荐）

```bash
cp .env.docker.example .env.docker     # 填上 DEEPSEEK_API_KEY
docker compose up --build              # 起 postgres + redis + api + orchestrator + worker
# 想开 3 个消费者（并行跑 DAG 的多个分支）：
docker compose up --build --scale worker=3
```

打开 http://localhost:8000/ 使用页面，http://localhost:8000/docs 看 API。

### 方式二：本地开发（SQLite，零外部服务，测试 1 秒跑完）

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                   # 填 DEEPSEEK_API_KEY
redis-server &                          # 只有 Redis 是必需的

uvicorn app.main:app --port 8000        # 终端 1：API
python -m app.orchestrator              # 终端 2：编排
python -m app.worker                    # 终端 3：执行（可以起多个）
```

API 起来后打开 http://localhost:8000/ 。

```bash
curl -X POST localhost:8000/workflows -H 'Content-Type: application/json' \
  -d '{"goal":"分别查一下北京和上海的人口，写一段对比总结","budget_usd":0.05}'
```

测试：`python -m pytest tests/ -q` → **310 passed**（不需要网络、不需要数据库、不需要 Redis）。

场景评测：`python -m evals.run_evals --check` → **24/24 场景通过**（同样离线可跑，覆盖计划校验 / 调度终态 / 治理 / 成本四类场景，报告见 `evals/report.md`）；Single-Agent vs Multi-Agent 同预算对照实验见 `evals/compare-report.md`；上下文截断回读、KV-Cache 前缀保护与配对安全压缩见 `app/context_compaction.py` 与 `docs/harness-dsh.md`。

### 前端可视化工作台（React 19 + TypeScript + React Flow）

源码位于 `frontend/`，`Dockerfile` 采用 `node:22-slim → python:3.12-slim` **真双阶段构建**自动编译输出至 `web/`，由 FastAPI 同源托管在 `/`（免 CORS，杜绝容器打包旧产物）：

- **DAG 实时拓扑视图**（React Flow）：按依赖自动分层展示节点角色、重试次数、关键路径高亮与实时状态流转；点击节点展开右侧步骤抽屉（工具入参/出参、截断回读标记、协作取消任务）；
- **SSE 健壮订阅**：显式 `addEventListener` 订阅全部具名事件（对接后端原生 `redis.asyncio` 「先订阅再吐快照」事件流），支持指数退避自动重连、150ms 突发事件刷新防抖合并与终态自动关闭；
- **HITL 审批队列**：实时展示待审批节点，支持填写审批意见并批准/拒绝驱动 DAG 继续或终止；
- **Trace 瀑布流 & 90% 预算闸门**：可视化 `duration_ms` vs `llm_ms` 耗时拆解、关键路径链、**Prefix KV-Cache 命中率与节省额**、**规划/执行/压缩三段成本拆解**与 90% 预算进度条。

```bash
cd frontend
pnpm install
pnpm dev       # 本地热重载开发（Vite 自动代理 API/SSE 到 127.0.0.1:8000）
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

### 目录

```
app/
  main.py              FastAPI 端点（薄：校验 + 映射错误码）
  planner.py           目标 → DAG（LLM + Function Calling）
  dag.py               DAG 数据结构与拓扑校验
  scheduler.py         纯函数：给定节点状态，算出这一轮该派发谁
  workflow_runner.py   调度器主循环（重试、审批门控、终态判定）
  orchestrator.py      轮询进程
  worker.py            队列消费循环（失败不影响进程存活）
  worker_runtime.py    任务级装配：角色档案 + 起止时间 + 事件
  agent_fc_persistent.py  Agent 循环（Function Calling + 全量落库 + 断点续跑）
  approvals.py         HITL 审批服务层（不 import Redis / FastAPI，可离线测）
  cost.py              token 计量与成本核算
  trace.py             时间线 / 关键路径（纯函数为主，可离线测）
  logging_setup.py     结构化 JSON 日志 + contextvars 上下文
  db.py                数据库访问层（SQLite / PostgreSQL 双方言适配）
  config.py            集中式配置（唯一读环境变量的地方）
```

工程配套：

```text
.github/workflows/ci.yml   单元测试 + 场景评测 + 评测报告 artifact
evals/                     场景评测：scenarios.jsonl + 评分卡（离线可跑）
docs/demo/                 演示与故障注入素材（真实跑出来的 /cost、/trace、压测、故障注入）
docs/demo/mcp.md           MCP 端到端演示：平台作为客户端调用 rag-agent 的检索工具
app/mcp/                   MCP 客户端 / 桥接 / 本平台自己的 MCP server
scripts/demo/              生成素材的脚本：capture_cost_trace / loadtest / fault_injection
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
| 迁移 DDL | `PRAGMA table_info` | `ADD COLUMN IF NOT EXISTS` | `ensure_schema()` 分方言 |

**业务 SQL 一行都不用改**，差异全部收在 `app/db.py` 里。
`DATABASE_URL` 设了就用 PG，否则用 SQLite 文件。

**为什么保留 SQLite**：310 项测试跑在临时 SQLite 上只要几秒、零外部依赖；PostgreSQL 侧支持可选 `psycopg_pool` 连接池复用。
"能换库"不等于"必须换库" —— 测试用 SQLite、生产用 PG 是最划算的组合。

---

## 7. 踩过的坑（每个都有回归测试）

| 坑 | 症状 | 教训 |
|---|---|---|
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
| `DEEPSEEK_API_KEY` | — | 必填 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com/v1` | |
| `DEEPSEEK_MODEL` | `deepseek-v4-flash` | |
| `DATABASE_URL` | — | 设了就用 PostgreSQL（优先复用 `psycopg_pool`） |
| `DATABASE_PATH` | `agent.db` | 未设 `DATABASE_URL` 时的 SQLite 文件 |
| `REDIS_URL` | `redis://localhost:6379/0` | |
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
- **`TEXT` 列尚未升级为 `TIMESTAMPTZ` / `JSONB`** —— 迁移先做到"两个方言都能跑"，
  类型升级是第二步（改动面在读写边界）。
- **编排器为 Active-Standby 主备模式**：已接入基于 Redis SET NX + Lua 续期的选主锁支持多副本热备自动切换，但同一时刻仍由单个 Leader 串行派发，暂不支持分片多活。
- **没有做速率限制和鉴权** —— 这是个学习项目，不是可以直接上公网的服务。
- **`search` 不是网页搜索**，只有北京 / 上海 / Python / Agent 四条本地数据。查不到返回「未找到」，不是索引故障。
