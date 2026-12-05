# DSH Harness 对照笔记

对照对象：本机 `@deepseek-ai/dsh` **0.2.2-rc.5**（`/home/asus/.npm-global/lib/node_modules/@deepseek-ai/dsh`）。结论都核对过安装包里的 `docs/` 和对应包的 `src/`，不是凭记忆。Codex CLI 只作公开文档对照，本机没有它的源码。

Harness 是包在模型外面的运行时：循环、上下文、工具、持久化、权限、编排。DSH 把这六层拆成可替换的 Cordis 插件，没有一块「改核心才能扩展」的特权代码。`agent-platform` 把同样的问题收进一张 SQLite 业务表加三个进程（API / Orchestrator / Worker）。两边都能把一次长任务跑完并恢复，事实来源不同，不要为了像 DSH 把表改成 JSONL。

## 1. 循环与终止

DSH 的一步是一次模型请求加它触发的工具；一轮是零步或多步。入口在 `docs/architecture.md` 的 Turn flow，时序在 `docs/agent-lifecycle.md`，实现在 `dsh-agent-loop/src/agent.ts`。

顺序：`turn/start` → 领取下一条输入 → `agent/pre-step`（可拒绝、可改写）→ `step/start` → `agent/request` → `prepareCall` → 才把 system / user 写入会话日志 → 从日志冻结本次请求 → 流式生成 → 工具批次 → `step/end`。工具还欠一次请求，或下一步输入已经到了，就再开一步。自然停之前有一个串行的 `agent/turn-stopping`，监听者可以拦住本轮。

两条不变量：

- **`prepareCall` 期间取消，system 和 user 都不落盘。** 适配器还没绑定成功，这次请求就不是事实。落了一半的前缀会让重试和回放看到一次从未发出的请求。`prepareRequest` 在 `prepareCall` 返回且 signal 未中止之后才把结果交给 `buildRequest` 写 `request/header`。
- **失败的一步必须补上尚未记录的 `tool/result`。** `turn()` 的 catch 用 `ToolCallRecovery.results()` 把缺的结果写回去，再抛出原错误。少一条结果，下一步历史里 tool call 和 result 对不齐，模型接口直接拒绝。

终止不靠模型自觉。`max_iterations` 一类的上限之外，DSH 把拒绝、空的首步、`max-tokens`（粘性，后面正常结束的步不能把它降回去）都记成明确的 turn end reason。

`agent-platform` 的循环在 `app/agent_fc_persistent.py`：最多 N 轮，工具结果原样 append，`NoProgressDetector`（`app/progress_guard.py`）连续两轮没有新 observation 就去掉 tools 再要一次最终答案。取消是 `app/cancellation.py` 改任务状态。

判断：**循环这一层已经有，而且终止条件更贴着业务（无进展、预算、审批）。** 缺的是「取消发生在提交前则这次请求完全不存在」这种日志级不变量。平台用任务状态表达取消，不需要照搬。

## 2. 上下文

DSH 的压缩不在循环脊柱上，是可选能力（`docs/subsystems/compaction.md`，`dsh-compaction` + `dsh-compaction-basic`）。模型看见的内容是 session log 的 surface 投影，不是一份越拼越长的数组。

锁的顺序在 `dsh-compaction-basic/src/region.ts`：先 `compaction/start`，再摘要，再写 `compaction/summary` 和带 `surfaceOp: replace` 的 `user/message`，**最后** `compaction/end`。中途崩溃留下一个没有 end 的 start，能认出来，而不是一个假装已经压完的 end。摘要不改旧事件，只把一段 surface 换成一条新的 user message。原始事件还在日志里。

另外两条：

- 压力在 `agent/pre-step` 触发；真正的上下文溢出在失败请求之后的 `agent/request-error` 里恢复。先跑可选的工具结果裁剪，再选摘要区间。裁剪已经把 surface 推进了，摘要失败也可以只靠裁剪重试。
- 区间可以切开一个过长的 turn，不能切开一对 tool call / result。`toolPairingBalancedBefore` / `After` 拒绝孤儿结果。

`agent-platform` 没有这一层。`agent_fc_persistent.py` 把 assistant 消息和 `role=tool` 的全文 append 进 `messages`，`resume()` 靠 step 上保存的 `llm_message` 把配对重建回来。工具输出没有长度上限，历史没有摘要。无进展提示是多插一条 user 消息，不是压缩。

判断：**这是唯一值得补的差距。** 下一次改动只做两件事：工具输出超过阈值就截断，并留下可以回读的指针；接近窗口再摘要一次，摘要不得拆开一对工具消息。不要上独立的压缩服务，也不要改表结构。

## 3. 工具与沙箱

DSH 的工具管线在 `docs/tool-execution-pipeline.md`。`tool/call` 先于执行写入日志。然后是 `tools/pre-execute`（钩子、权限、沙箱）→ 只允许拒绝或弃权的单调 guard → `tools/execute` → 工具体 → `tools/post-execute` → 收成一条 `tool/result`。拒绝、审批不可用、快照抛错，都归一成 `isError` 的结果，不把异常甩出循环。

沙箱（`docs/subsystems/sandbox.md`）只约束子进程的文件效果：`read-only`、`workspace-write`、`danger-full-access`。前两档才包一层 bwrap / Landlock / Seatbelt；`danger-full-access` 不调用 sandbox。网络不在这个词表里。后端可以报告 `partial`，调用方不能把部分限制当成完全限制。

平台的工具是 `app/tools.py` 里的白名单函数，外加 `app/mcp/` 的双向 MCP。失败变成返回给模型的字符串（fail-soft），重试在 `app/retry.py`。没有进程级文件隔离。

判断：**工具协议和失败回喂已经有。沙箱是刻意不做的差距。** 面试时直接说：副作用现在靠工具白名单和审批挡住，没有 OS 级文件隔离；DSH 和 Codex 都把「技术上做不到」和「做之前要问人」分成两套。

## 4. 状态与恢复

DSH 的事实来源是 append-only session log（`docs/architecture.md` Session log，`docs/subsystems/session.md`）。模型看见的历史、fork、resume、计费都从这份日志投影。`assistant/message` 带上产生它的那条压缩流；失败但已结束的尝试记 `assistant/attempt`，不进模型历史。进程在落盘前死掉，这次尝试就没有持久记录。压缩用 surface replace，不改已经写下的事件。

平台的事实来源是 SQLite。`app/workflow_store.py` 存 workflow、node、task；`app/recovery.py` 做两件不同的事：`RUNNING` 租约过期或超时通过条件 UPDATE（校验 `status = 'RUNNING'` + 过期条件与 `rowcount`）标 `FAILED`（worker 死了，调度器不会重派），`PENDING` 丢了 Redis 消息则重新入队（worker 取到后通过条件 UPDATE `WHERE id = ? AND status = 'PENDING'` 加 `rowcount == 1` 原子抢占，抢不到就跳过，所以重投不会执行两次）。事件总线 `app/events.py` 只负责通知前端，不是模型上下文。

判断：**相同点是都能从持久状态恢复；不同点是 DSH 能重放任意一次模型请求，平台能恢复 DAG 和多 worker。** 不要把业务表改成 JSONL。表已经能回答「这个节点为什么重跑」，日志回答不了调度问题。

## 5. 权限与护栏

DSH 的审批（`docs/subsystems/approval.md`）问的是这一次动作能不能做。结果只有四种：`allowed-once`、`rejected`、`cancelled`、`unavailable`。缺应答、应答者抛错、没有应答者，都是 `unavailable`，调用方拒绝。`allowed-once` 不自动变成永久允许。会话策略 `ask | never` 写在日志里，`never` 不询问任何人，直接拒绝。

平台的审批在 `app/approvals.py`：`PENDING → APPROVED` 后任务回到 `PENDING` 重新入队，人类意见追加进 `question`；`REJECTED` 把任务标 `CANCELLED`、workflow 标 `FAILED`，不走节点重试。等待只存在于数据库，worker 不 sleep。预算在 `app/cost.py`：花到名义预算的 90%（`>=`）就停，无预算（`None`）和预算 0 是两件事。

判断：**HITL 和预算闸门已经对齐 DSH 的 approval + 护栏，而且拒绝语义更贴 DAG（否决是确定失败，不重试）。** 缺的是 `unavailable` 和「只允许这一次」的显式枚举。现在没有应答通道时行为取决于调用方有没有注入 `request_approval`，值得在面试里主动说成已知边界，不必先改。

## 6. 编排与评测

DSH 的 Agent Teams 是根会话上可选的共享任务板（`docs/architecture.md`）。普通子代理自己管身份、消息和收件箱。循环默认是单代理的 step，多代理不是默认路径。

平台把多代理做成一等结构：`app/planner.py` 产出 DAG，`app/dag.py` 给出当前可运行节点，`app/orchestrator.py` 每个 tick 先收割僵尸和孤儿任务，再派发、发 `node_dispatched` / `node_waiting_approval`。`evals/` 有场景集。这是平台比 DSH 默认循环更靠前的一层，不是要向 DSH 看齐的缺口。

判断：**编排保持自己的 DAG，不要收成 DSH 式的单循环加可选任务板。** 评测上还没做的是同一预算下单代理对多代理，那是实验，不是这次拆解的范围。

## Codex CLI（只作对照，未读源码）

公开文档里的四点，用来回答「你比较过 Codex 吗」，不能说成读过实现：

- 循环建在 Responses API 上：组初始上下文、流式输出、执行工具、再请求。见 OpenAI 关于 Codex harness 的说明。
- 压缩有阈值。第三方对 CLI 的逆向说明写过大约 90% 窗口触发；这是二手描述，面试时不要把具体常数说成官方不变量。
- 沙箱和审批分开。沙箱档位是 `read-only | workspace-write | danger-full-access`，审批策略决定越界前要不要问人。和 DSH 同形，DSH 的源码能对上，Codex 的不能。
- `codex exec --json` 是无头事件流。对应平台的 SSE，不是对应 SQLite。

## 总表

| 层 | 已有 | 差距 | 刻意不做 |
|---|---|---|---|
| 循环与终止 | 有上限的 FC 循环、无进展强制收尾、任务级取消 | 提交前取消不落「半次请求」——用任务状态表达即可 | 把循环改成 DSH 的事件驱动 step |
| 上下文 | step 级 `llm_message`，resume 能重建 tool 配对；**已补 `app/context_compaction.py`（大工具输出截断 + `read_tool_output` 回读指针 + 工具配对安全压缩）** | — | 独立压缩服务、surface replace 日志 |
| 工具 | 白名单、fail-soft、MCP、重试 | — | OS 级沙箱（bwrap / Landlock） |
| 状态 | SQLite 为事实来源；僵尸 RUNNING 与孤儿 PENDING 分两条恢复 | — | 为了能重放请求改成 append-only JSONL |
| 权限 | HITL 不占 worker；拒绝不重试；90% 预算闸门 | 无应答时没有显式的 `unavailable` | 把审批和沙箱合成一个开关 |
| 编排 | DAG、多 worker、审批节点、evals、**单/多 Agent 同预算对照（`evals/compare-report.md`）** | — | 退回单代理循环 |

> 更新：第二行与第六行对照实验均已落地（见 `app/context_compaction.py`、`tests/test_context_compaction.py` 与 `evals/compare-report.md`），零表结构变更。
