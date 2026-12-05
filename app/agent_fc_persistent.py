from concurrent.futures import ThreadPoolExecutor
import contextvars
from typing import List, Dict, Any, Callable
import json
import logging
import sqlite3
import uuid
from datetime import datetime
from app.config import get_settings
from app.context_compaction import (
    COMPACTION_SYSTEM_PROMPT,
    READ_TOOL_OUTPUT_TOOL,
    compact_messages,
    read_persisted_tool_output,
    truncate_tool_output,
)
from app.cost import task_budget_status
from app.db import connect as connect_db, utc_now_ms
from app.progress_guard import NO_PROGRESS_HINT, NoProgressDetector
from app.tools import REQUEST_APPROVAL_TOOL, TOOLS, tools as TOOL_SCHEMAS


logger = logging.getLogger(__name__)


class AgentFCPersistentExecutor:
    """Function Calling 版 Agent 执行器 + 状态持久化"""

    def __init__(
        self,
        llm_client,
        model: str = "deepseek-v4-flash",
        max_iterations: int = 5,
        db_path: str = "agent.db",
        on_step: Callable[[dict], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        system_prompt: str | None = None,
        tool_names: tuple[str, ...] | None = None,
        request_approval: Callable[[str, str], str] | None = None,
        max_tool_output_chars: int | None = None,
        context_char_budget: int | None = None,
        compaction_trigger_ratio: float | None = None,
        compaction_summarizer: Callable[[str], Any] | None = None,
    ):
        self.llm_client = llm_client
        self.model = model
        self.max_iterations = max_iterations
        self.db_path = db_path
        self.task_id = None
        self.trajectory: List[Dict[str, Any]] = []
        self.on_step = on_step
        self.should_stop = should_stop
        # 阶段 5-E：角色档案注入。system_prompt=None 用默认提示词；
        # tool_names=None 用全部工具，() 表示这个角色不给任何工具。
        self.system_prompt = system_prompt
        self.tool_names = tool_names
        # 阶段 6-D：动态审批。Agent 调用 request_human_approval 时用它建审批记录
        # （签名：task_id, reason -> approval_id）。不注入时，一旦请求审批就报错
        # （fail closed：宁可失败，也不能假装批准过）。
        self.request_approval = request_approval
        # 无进展检测：连续多轮拿不到新信息就强制收尾（阶段 1 任务 1-F 的落地）
        self.progress_detector = NoProgressDetector()
        # 上下文工程：大工具输出截断 + 接近窗口时按工具配对安全边界压缩早期历史
        cfg = get_settings()
        self.max_tool_output_chars = (
            cfg.max_tool_output_chars if max_tool_output_chars is None else max_tool_output_chars
        )
        self.context_char_budget = (
            cfg.context_char_budget if context_char_budget is None else context_char_budget
        )
        self.compaction_trigger_ratio = (
            cfg.compaction_trigger_ratio if compaction_trigger_ratio is None else compaction_trigger_ratio
        )
        self.compaction_summarizer = compaction_summarizer
        self._has_truncated_output = False
        self.truncation_count = 0
        self.compaction_count = 0
        self._last_compacted_msg_count = -1

    def _get_connection(self):
        """获取数据库连接（统一走 app.db，带 busy_timeout + WAL，避免并发写锁冲突）"""
        return connect_db(self.db_path)

    # 阶段 6-D：审批规则对**所有角色**生效（和"控制面工具不参与角色裁剪"配套）。
    # 只把工具挂上去、不在提示词里说明什么时候用它，LLM 基本不会主动调用。
    APPROVAL_RULE = (
        "\n\n【人工审批规则】在执行不可逆或对外的动作之前"
        "（对外发布/发送、发邮件或消息、花钱、删除数据、写入外部系统），"
        "必须先调用 request_human_approval 请求人类批准；"
        "批准后你会收到人类的意见，请按意见继续。"
        "查询、分析、写作这类只读步骤不要调用它。"
    )

    def _build_system_prompt(self) -> str:
        """系统提示词：角色档案注入的 self.system_prompt 优先，否则用默认提示词。

        无论哪种情况都追加审批规则 —— 它是控制面约束，不属于角色设定。
        """
        base = self.system_prompt or (
            "你是一个智能助手，可以调用工具来回答问题。"
            "当需要工具时直接调用，不要输出 Thought/Action 文本格式。"
            "当你有足够信息时，直接给出最终答案。"
        )
        return base + self.APPROVAL_RULE

    def _tools_kwargs(self) -> dict:
        """构造传给 LLM 的工具参数（阶段 5-E：按角色裁剪工具集）。

        - self.tool_names is None → 全部工具（兼容阶段 1-4 的老调用）；
        - 按名字过滤后还有工具 → {"tools": [...]}；
        - 过滤后为空（如 writer 角色）→ 返回空字典，**完全省略 tools 参数**。

        为什么"没有工具"要省略、而不是传 `tools=[]`（2026-09-17 实测验过）：
        - OpenAI 官方接口会 400：`Invalid 'tools': expected an array with at least
          one element, but received an empty array`；
        - **DeepSeek 兼容层实测是容忍的**（传 tools=[] 照样返回成功），
          但这是未文档化的宽容行为，不能当成契约来依赖；
        - 所以省略该参数是唯一跨厂商都安全的写法——按最严格的接口写代码。
        """
        # 阶段 6-D：控制面工具（请求人工审批）和业务工具分开算 ——
        # 它是"所有角色的通用能力"，不该被角色档案的工具裁剪掉：
        # 恰恰是 writer 这种"要对外发布"的角色最需要它。
        if self.tool_names is None:
            selected = list(TOOL_SCHEMAS)
        else:
            selected = [
                schema for schema in TOOL_SCHEMAS
                if schema["function"]["name"] in self.tool_names
            ]
        control_tools = [REQUEST_APPROVAL_TOOL]
        # KV-Cache 前缀保护（对标 Manus / Anthropic Context Engineering）：
        # 只要角色拥有业务工具，就从第 0 轮静态挂载 read_tool_output，绝不在任务中途
        # 发生截断后才动态追加 tools schema —— 否则会在上下文最肥的一轮瞬间击穿前缀缓存。
        if selected:
            control_tools.append(READ_TOOL_OUTPUT_TOOL)
        return {"tools": selected + control_tools}

    @staticmethod
    def _parse_tool_args(raw_arguments: Any) -> tuple[dict[str, Any] | None, str | None]:
        """安全解析模型输出的 tool_call.function.arguments；失败返回 fail-soft 错误文案。"""
        if isinstance(raw_arguments, dict):
            return raw_arguments, None
        if raw_arguments is None or (isinstance(raw_arguments, str) and not raw_arguments.strip()):
            return {}, None
        try:
            parsed = json.loads(raw_arguments)
        except (TypeError, json.JSONDecodeError) as err:
            return None, f"工具参数 JSON 解析失败: {err}。请修正为合法 JSON 对象后重试。"
        if not isinstance(parsed, dict):
            return None, "工具参数必须是 JSON 对象，请修正后重试。"
        return parsed, None

    def _call_tool(self, tool_name: str, tool_args: dict) -> str:
        """执行工具调用"""
        if tool_name == "read_tool_output":
            try:
                return read_persisted_tool_output(
                    self.db_path,
                    self.task_id,
                    step=tool_args.get("step"),
                    tool_index=tool_args.get("tool_index", 0),
                    offset=tool_args.get("offset", 0),
                    limit=tool_args.get("limit", 2000),
                    max_limit=max(2000, self.max_tool_output_chars),
                )
            except Exception as e:
                return f"工具执行出错: {str(e)}"

        if tool_name not in TOOLS:
            return f"错误：工具 '{tool_name}' 不存在。可用工具：{list(TOOLS.keys())}"

        try:
            result = TOOLS[tool_name](**tool_args)
            return result
        except Exception as e:
            return f"工具执行出错: {str(e)}"

    def _record_compaction_usage(
        self, input_tokens: int, output_tokens: int, cached_input_tokens: int = 0
    ) -> None:
        """把上下文压缩摘要调用的 token 累加落库，纳入 /cost、/trace 与 90% 预算闸门。"""
        if not self.task_id or (input_tokens == 0 and output_tokens == 0 and cached_input_tokens == 0):
            return
        conn = self._get_connection()
        try:
            conn.execute(
                """
                UPDATE tasks
                SET compaction_input_tokens = COALESCE(compaction_input_tokens, 0) + ?,
                    compaction_output_tokens = COALESCE(compaction_output_tokens, 0) + ?,
                    compaction_cached_tokens = COALESCE(compaction_cached_tokens, 0) + ?,
                    updated_at = datetime('now')
                WHERE id = ?
                """,
                (input_tokens, output_tokens, cached_input_tokens, self.task_id),
            )
            conn.commit()
        finally:
            conn.close()

    @classmethod
    def _extract_custom_compaction_result(cls, raw_result: Any) -> tuple[str, tuple[int, int, int]]:
        """解析自定义 compaction_summarizer 的返回值并提取可选 token 用量。

        支持三种返回形式：
        1. `str`：仅摘要文本，不含用量（记 0）；
        2. `(summary_text, usage)` 二元组：usage 可为 `(in, out)`、`(in, out, cached)`、
           dict（`input_tokens`/`prompt_tokens` 等）或带 `.usage` 的对象；
        3. LLM 响应对象（带 `.choices` 与 `.usage`）：提取首条文本与用量。
        """
        if isinstance(raw_result, tuple) and len(raw_result) == 2:
            summary_text, usage_obj = raw_result
            text = str(summary_text or "").strip()
            if isinstance(usage_obj, tuple):
                in_tok = int(usage_obj[0]) if len(usage_obj) > 0 else 0
                out_tok = int(usage_obj[1]) if len(usage_obj) > 1 else 0
                cached_tok = int(usage_obj[2]) if len(usage_obj) > 2 else 0
                return text, (in_tok, out_tok, max(0, min(cached_tok, in_tok)))
            if isinstance(usage_obj, dict):
                in_tok = int(usage_obj.get("input_tokens", usage_obj.get("prompt_tokens", 0)) or 0)
                out_tok = int(usage_obj.get("output_tokens", usage_obj.get("completion_tokens", 0)) or 0)
                cached_tok = int(
                    usage_obj.get("cached_input_tokens", usage_obj.get("prompt_cache_hit_tokens", 0)) or 0
                )
                return text, (in_tok, out_tok, max(0, min(cached_tok, in_tok)))
            if hasattr(usage_obj, "usage"):
                return text, cls._extract_usage_detail(usage_obj)
            if hasattr(usage_obj, "prompt_tokens") or hasattr(usage_obj, "completion_tokens"):
                fake_resp = type("_Resp", (), {"usage": usage_obj})()
                return text, cls._extract_usage_detail(fake_resp)
            return text, (0, 0, 0)
        if hasattr(raw_result, "choices"):
            text = (raw_result.choices[0].message.content or "").strip()
            return text, cls._extract_usage_detail(raw_result)
        return str(raw_result or "").strip(), (0, 0, 0)

    def _summarize_for_compaction(self, transcript: str) -> str:
        """调用摘要器生成早期历史摘要并记录 token 成本；异常由调用方回退确定性摘要。"""
        if self.compaction_summarizer is not None:
            raw_result = self.compaction_summarizer(transcript)
            summary_text, (in_tok, out_tok, cached_tok) = self._extract_custom_compaction_result(raw_result)
            self._record_compaction_usage(in_tok, out_tok, cached_tok)
            return summary_text
        response = self.llm_client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": COMPACTION_SYSTEM_PROMPT},
                {"role": "user", "content": transcript},
            ],
            max_tokens=512,
        )
        in_tok, out_tok, cached_tok = self._extract_usage_detail(response)
        self._record_compaction_usage(in_tok, out_tok, cached_tok)
        return (response.choices[0].message.content or "").strip()

    def _maybe_compact_messages(self, system_prompt: str, messages: list) -> list:
        """在调用 LLM 前检查上下文压力；避免同一消息长度下重复死循环压缩。"""
        if len(messages) == self._last_compacted_msg_count:
            return messages
        result = compact_messages(
            system_prompt,
            messages,
            char_budget=self.context_char_budget,
            trigger_ratio=self.compaction_trigger_ratio,
            summarizer=self._summarize_for_compaction,
        )
        if result.compacted:
            self.compaction_count += 1
            self._last_compacted_msg_count = len(result.messages)
            logger.info(
                "context_compacted",
                extra={
                    "before_chars": result.before_chars,
                    "after_chars": result.after_chars,
                    "compacted_groups": result.compacted_groups,
                },
            )
            return result.messages
        return messages

    def _create_task(self, question: str) -> str:
        """创建任务记录并返回 task_id"""
        task_id = str(uuid.uuid4())
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO tasks (id, question, status, max_iterations)
                VALUES (?, ?, 'RUNNING', ?)
            """, (task_id, question, self.max_iterations))
            conn.commit()
        finally:
            # 必须 try/finally 关闭连接：异常路径漏关会泄漏写锁，
            # 让后续写操作一直等到 busy_timeout 超时（2026-09-17 实测卡 30 秒）。
            conn.close()
        return task_id

    def _update_task_status(self, status: str, answer: str = None):
        """更新任务状态"""
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            if answer:
                cursor.execute("""
                    UPDATE tasks
                    SET status = ?, answer = ?, updated_at = datetime('now')
                    WHERE id = ?
                """, (status, answer, self.task_id))
            else:
                cursor.execute("""
                    UPDATE tasks
                    SET status = ?, updated_at = datetime('now')
                    WHERE id = ?
                """, (status, self.task_id))
            conn.commit()
        finally:
            conn.close()

    def _get_approval_status(self, approval_id: str):
        """读一条审批记录，返回 (status, comment)。

        抽成一个方法而不是在 resume() 里直接写 SQL：审批决定的读取**只有一处实现**，
        将来换存储（比如阶段 8 换 PostgreSQL）只改这里。
        找不到记录时返回 (None, None)，由调用方决定怎么处理。
        """
        conn = self._get_connection()
        try:
            row = conn.execute(
                "SELECT status, comment FROM approvals WHERE id = ?", (approval_id,)
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None, None
        return row[0], row[1]

    @staticmethod
    def _extract_usage_detail(response) -> tuple[int, int, int]:
        """从 LLM 响应提取 (input_tokens, output_tokens, cached_input_tokens)。

        同时兼容 DeepSeek（prompt_cache_hit_tokens）与 OpenAI（prompt_tokens_details.cached_tokens）。
        计量代码不能因拿不到字段而拖垮主流程 —— 拿不到统一记 0。
        """
        usage = getattr(response, "usage", None)
        if usage is None:
            return 0, 0, 0
        input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "completion_tokens", 0) or 0)

        cached = getattr(usage, "prompt_cache_hit_tokens", None)
        if cached is None:
            details = getattr(usage, "prompt_tokens_details", None)
            if isinstance(details, dict):
                cached = details.get("cached_tokens", 0)
            elif details is not None:
                cached = getattr(details, "cached_tokens", 0)
        cached_tokens = max(0, min(int(cached or 0), input_tokens))
        return input_tokens, output_tokens, cached_tokens

    @staticmethod
    def _extract_usage(response) -> tuple[int, int]:
        """向后兼容的二元组用量提取接口 (input_tokens, output_tokens)。"""
        in_tok, out_tok, _ = AgentFCPersistentExecutor._extract_usage_detail(response)
        return in_tok, out_tok

    def _save_step(self, iteration: int, step_type: str, tool_name: str = None,
                   tool_args: dict = None, observation: str = None, answer: str = None,
                   llm_message = None, input_tokens: int = 0, output_tokens: int = 0,
                   started_at: str = None, cached_input_tokens: int = 0):
        """保存步骤到数据库

        Args:
            llm_message: LLM 的原始 message 对象（含 tool_calls、reasoning_content 等厂商字段）
            input_tokens / output_tokens / cached_input_tokens: 这一步那次 LLM 调用的 token 与缓存命中数
            started_at: **这次 LLM 调用开始**的时刻（阶段 7-C）。
        """
        step_id = str(uuid.uuid4())
        conn = self._get_connection()
        try:
            cursor = conn.cursor()

            # 把 LLM message 序列化成 JSON 字符串存储
            llm_message_json = None
            if llm_message:
                # 转成字典再序列化（message 是 Pydantic 对象，需要先转 dict）
                llm_message_json = json.dumps(llm_message.model_dump() if hasattr(llm_message, 'model_dump') else llm_message)

            cursor.execute("""
                INSERT INTO steps (id, task_id, iteration, type, tool_name, tool_args, observation, started_at, finished_at, llm_message_json, input_tokens, output_tokens, cached_input_tokens)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                step_id,
                self.task_id,
                iteration,
                step_type,
                tool_name,
                json.dumps(tool_args) if tool_args else None,
                observation or answer,
                started_at or utc_now_ms(),
                utc_now_ms(),
                llm_message_json,
                input_tokens,
                output_tokens,
                cached_input_tokens,
            ))

            conn.commit()
        finally:
            conn.close()
        step_log_extra = {
            "step_type": step_type,
            "tool_name": tool_name,
            "iteration": iteration,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cached_input_tokens": cached_input_tokens,
        }
        logger.info("step_saved", extra=step_log_extra)

    def _notify_step(self, step: dict) -> None:
        """向外部通知一步执行完成；具体通知方式由调用方注入。"""
        if self.on_step:
            self.on_step(step)

    def _is_stop_requested(self) -> bool:
        """检查外部是否请求在安全点停止当前任务。"""
        return bool(self.should_stop and self.should_stop())

    def _budget_guard(self, iteration: int) -> Dict[str, Any] | None:
        """每一次 LLM 调用**之前**的预算闸门（阶段 7-A-2）。

        返回 None = 放行，继续调 LLM；返回 dict = 已终止，调用方直接把它 return 出去。

        这是思考题 31 的落地：**先检查、后消费**。
        放在调用之后检查，钱已经花掉了，那叫事后追认，不叫闸门。

        谁来调用它：run() 和 resume() 的循环各一处，都紧贴 create() 之前。
        **闸门只装在一个入口上就不算闸门** —— 审批批准后走的是 resume，
        那条路上的花费一样要受预算约束。

        超支时做两件事：
          1. self._update_task_status("BUDGET_EXCEEDED", 一句人能看懂的理由)
             用 BUDGET_EXCEEDED 而不是 FAILED：调度器一看就知道这是**确定性失败**
             （重试必然再次超支），不能白耗节点级重试的额度。
          2. 返回 {"success": False, "status": "BUDGET_EXCEEDED", "budget_exceeded": True,
                   "task_id": self.task_id, "answer": 理由,
                   "trajectory": self.trajectory, "iterations": iteration}
             形状对齐"暂停等审批"的返回值：调用方靠 status 一个字段就能判断原因。

        数据从哪来：app.cost.task_budget_status(self.db_path, self.task_id, self.model)。
        注意它每次都会查库 —— 预算要按**最新**的累计花费判，缓存一份在内存里就会漏判。
        """
        if self.task_id is None:
            return None
        budget_status = task_budget_status(self.db_path, self.task_id, self.model)
        exceeded = budget_status.get("exceeded", False)
        if exceeded:
            reason = (
                f"预算超支：已花 {budget_status.get('spent_usd')} USD，"
                f"预算 {budget_status.get('budget_usd')} USD，"
                f"闸门 {budget_status.get('gate_usd')} USD，"
                f"剩余 {budget_status.get('remaining_usd')} USD"
            )
            self._update_task_status("BUDGET_EXCEEDED", reason)
            # 用 WARNING 而不是 ERROR：这不是程序出错，是**预设的闸门正常生效**。
            # 日志里带上 spent/budget/remaining，事后能直接算超了多少，不用再查库。
            logger.warning("budget_exceeded", extra={
                "spent_usd": budget_status.get("spent_usd"),
                "budget_usd": budget_status.get("budget_usd"),
                "gate_usd": budget_status.get("gate_usd"),
                "remaining_usd": budget_status.get("remaining_usd"),
            })
            return {
                "success": False,
                "status": "BUDGET_EXCEEDED",
                "budget_exceeded": True,
                "task_id": self.task_id,
                "answer": reason,
                "trajectory": self.trajectory,
                "iterations": iteration,
            }
        return None
   

    def run(self, user_input: str, task_id: str | None = None, *, claimed: bool = False) -> Dict[str, Any]:
        """运行 Function Calling 版 Agent 循环（带持久化）。

        Args:
            task_id: 复用已有任务行 ID；为 None 时自动新建 RUNNING 任务。
            claimed: 调用方是否已通过 `claim_task` 原子抢占该任务（Worker 路径为 True）。
                当 `task_id` 非空且 `claimed=False` 时，本方法执行条件 UPDATE + rowcount 校验，
                未抢到则直接跳过，防止重复执行。
        """
        if task_id is None:
            self.task_id = self._create_task(user_input)
        else:
            self.task_id = task_id
            if not claimed:
                conn = self._get_connection()
                try:
                    cur = conn.execute(
                        "UPDATE tasks SET status = 'RUNNING', updated_at = datetime('now') "
                        "WHERE id = ? AND status = 'PENDING'",
                        (task_id,),
                    )
                    conn.commit()
                    if cur.rowcount != 1:
                        return {
                            "success": False,
                            "task_id": task_id,
                            "status": "SKIPPED",
                            "answer": "任务已被其他执行器抢占或不在 PENDING 状态",
                            "trajectory": self.trajectory,
                            "iterations": 0,
                            "skipped": True,
                        }
                finally:
                    conn.close()

        system_prompt = self._build_system_prompt()
        messages = [{"role": "user", "content": user_input}]

        try:
            for iteration in range(self.max_iterations):
                if self._is_stop_requested():
                    return {
                        "success": False,
                        "task_id": self.task_id,
                        "answer": "任务已取消",
                        "trajectory": self.trajectory,
                        "iterations": iteration,
                        "cancelled": True,
                    }
                # 闸门①（7-A-2）：紧贴下面那次 create() 之前判预算，超了直接 return。
                # 放在 create() 之后等于钱已经花掉了 —— 那叫事后追认，不叫闸门。
                stopped = self._budget_guard(iteration)
                if stopped:
                    return stopped

                # 阶段 7-C：调用**之前**取时间。finished_at 在写 step 时取 ——
                # 两者之差就是这次 LLM 调用的真实延迟（追踪的原始数据）。
                messages = self._maybe_compact_messages(system_prompt, messages)
                call_started_at = utc_now_ms()
                response = self.llm_client.chat.completions.create(
                    model=self.model,
                    messages=[{"role": "system", "content": system_prompt}] + messages,
                    max_tokens=1024,
                    **self._tools_kwargs(),
                )
                message = response.choices[0].message
                # 阶段 7-A + P1：提取 (input, output, cached_input) 三元组用于成本、缓存命中率与闸门
                usage = self._extract_usage_detail(response)

                result = self._handle_llm_message(
                    message, messages, system_prompt, iteration, self.task_id, usage,
                    call_started_at,
                )
                if result is not None:
                    return result

            # 达到最大迭代次数
            self._update_task_status("FAILED", "达到最大迭代次数，未能完成任务")

            return {
                "success": False,
                "task_id": self.task_id,
                "answer": "达到最大迭代次数，未能完成任务",
                "trajectory": self.trajectory,
                "iterations": self.max_iterations,
            }

        except Exception as e:
            # 异常时更新任务状态为 FAILED
            self._update_task_status("FAILED", f"执行出错: {str(e)}")
            raise

    def _execute_tool_batch(
        self, tool_calls: list[Any]
    ) -> tuple[list[str], list[dict[str, Any]], list[str]]:
        """并发执行同一轮的多个工具调用（保持原始返回顺序，并透传 contextvars 日志上下文）。"""
        prepared: list[tuple[int, str, dict[str, Any], str | None]] = []
        for idx, tc in enumerate(tool_calls):
            name = tc.function.name
            parsed_args, parse_err = self._parse_tool_args(tc.function.arguments)
            if parse_err is not None:
                prepared.append((idx, name, {"_raw_arguments": str(tc.function.arguments)}, f"错误：{parse_err}"))
            else:
                prepared.append((idx, name, parsed_args or {}, None))

        valid_items = [item for item in prepared if item[3] is None]
        obs_by_idx: dict[int, str] = {
            idx: err_msg for idx, _name, _args, err_msg in prepared if err_msg is not None
        }

        if len(valid_items) == 1:
            idx, name, args, _ = valid_items[0]
            obs_by_idx[idx] = self._call_tool(name, args)
        elif len(valid_items) > 1:
            max_workers = min(len(valid_items), 4)
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = {}
                for idx, name, args, _ in valid_items:
                    ctx = contextvars.copy_context()
                    futures[idx] = pool.submit(ctx.run, self._call_tool, name, args)
                for idx, fut in futures.items():
                    obs_by_idx[idx] = fut.result()

        tool_names = [name for _idx, name, _args, _err in prepared]
        tool_args_list = [args for _idx, _name, args, _err in prepared]
        observations = [obs_by_idx[idx] for idx, _name, _args, _err in prepared]
        return tool_names, tool_args_list, observations

    def _handle_llm_message(
        self, message: Any, messages: list, system_prompt: str, iteration: int,
        task_id: str, usage: tuple[int, ...] = (0, 0, 0), started_at: str = None,
    ) -> Dict[str, Any] | None:
        in_tok = int(usage[0]) if len(usage) > 0 else 0
        out_tok = int(usage[1]) if len(usage) > 1 else 0
        cached_tok = int(usage[2]) if len(usage) > 2 else 0

        # ---- 情况 0：Agent 主动请求人工审批（阶段 6-D 动态审批）----
        # 扫描整批 tool_calls（不能只看 tool_calls[0]）：若模型同轮混排普通工具与
        # request_human_approval，按 fail-closed 原则先挂起审批，绝不绕过审批先执行副作用工具。
        # 注意**不存 llm_message、也不回传 tool_result**：留下悬空的 tool_call 会让
        # 下次 resume 重建 messages 时违反"每个 tool_call 必须有配对 tool_result"（思考题 8）。
        approval_call = next(
            (tc for tc in (message.tool_calls or []) if tc.function.name == "request_human_approval"),
            None,
        )
        if approval_call is not None:
            parsed_args, parse_err = self._parse_tool_args(approval_call.function.arguments)
            tool_args = (
                parsed_args
                if parsed_args is not None
                else {"_raw_arguments": str(approval_call.function.arguments)}
            )
            reason = tool_args.get("reason") or (
                f"参数解析异常（{parse_err}）" if parse_err else "无理由"
            )
            proposed_action = tool_args.get("proposed_action") or "无拟执行动作"
            sibling_tools = [
                tc.function.name for tc in message.tool_calls if tc is not approval_call
            ]
            if sibling_tools:
                proposed_action = f"{proposed_action}（同轮待确认工具：{', '.join(sibling_tools)}）"

            if not self.request_approval:
                raise RuntimeError(
                    "Agent 请求人工审批，但未注入 request_approval 回调，无法继续。"
                    "请在初始化 AgentFCPersistentExecutor 时传入 request_approval 参数。"
                )

            approval_id = self.request_approval(task_id, f"{reason}（拟执行：{proposed_action}）")

            # 存一条 step，注意不要传 llm_message（否则 resume 会报错）
            self._save_step(
                iteration=iteration + 1,
                step_type="approval_request",
                tool_name="request_human_approval",
                tool_args={**tool_args, "approval_id": approval_id},
                observation="等待人工审批",
                input_tokens=in_tok,
                output_tokens=out_tok,
                cached_input_tokens=cached_tok,
                started_at=started_at,
            )
            self.trajectory.append({
                "iteration": iteration + 1,
                "type": "approval_request",
                "tool_name": "request_human_approval",
                "tool_args": {**tool_args, "approval_id": approval_id},
                "observation": "等待人工审批",
            })
            self._notify_step(self.trajectory[-1])

            self._update_task_status("WAITING_APPROVAL")
            return {
                "success": False,
                "task_id": task_id,
                "status": "WAITING_APPROVAL",
                "approval_id": approval_id,
                "trajectory": self.trajectory,
                "iterations": iteration + 1,
            }

        # ---- 情况 1：调用工具（多工具同轮并发执行，按原始顺序回填配对消息）----
        if message.tool_calls:
            messages.append(message)

            tool_names, tool_args_list, observations = self._execute_tool_batch(message.tool_calls)
            for tool_idx, (tool_call, observation) in enumerate(zip(message.tool_calls, observations)):
                model_observation, was_truncated = truncate_tool_output(
                    observation,
                    self.max_tool_output_chars,
                    step=iteration + 1,
                    tool_index=tool_idx,
                )
                if was_truncated:
                    self._has_truncated_output = True
                    self.truncation_count += 1

                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": model_observation,
                })

            if len(tool_names) == 1:
                step_tool_name = tool_names[0]
                step_tool_args = tool_args_list[0]
                step_observation = observations[0]
            else:
                step_tool_name = json.dumps(tool_names, ensure_ascii=False)
                step_tool_args = tool_args_list
                step_observation = json.dumps(observations, ensure_ascii=False)

            self._save_step(
                iteration=iteration + 1,
                step_type="tool_call",
                tool_name=step_tool_name,
                tool_args=step_tool_args,
                observation=step_observation,
                # 必须存原始 assistant 消息，否则 resume() 无法重建 tool_call / tool_result 配对
                llm_message=message,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cached_input_tokens=cached_tok,
                started_at=started_at,
            )
            self.trajectory.append({
                "iteration": iteration + 1,
                "type": "tool_call",
                "tool_name": step_tool_name,
                "tool_args": step_tool_args,
                "observation": step_observation,
            })
            self._notify_step(self.trajectory[-1])

            if self.progress_detector.observe(observations):
                # 连续 N 轮零新信息 → 强制收尾；本轮 tool_call 已占 iteration+1
                return self._force_final_answer(system_prompt, messages, iteration + 2)
            if self.progress_detector.consecutive_no_progress > 0:
                messages.append({"role": "user", "content": NO_PROGRESS_HINT})
            return None

        # ---- 情况 2：直接回答 ----
        if message.content:
            self._save_step(
                iteration=iteration + 1,
                step_type="final_answer",
                answer=message.content,
                llm_message=message,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cached_input_tokens=cached_tok,
                started_at=started_at,
            )
            self.trajectory.append({
                "iteration": iteration + 1,
                "type": "final_answer",
                "answer": message.content,
            })
            self._notify_step(self.trajectory[-1])
            self._update_task_status("COMPLETED", message.content)
            return {
                "success": True,
                "task_id": self.task_id,
                "answer": message.content,
                "trajectory": self.trajectory,
                "iterations": iteration + 1,
            }

        # ---- 情况 3：空响应（模型这一轮什么都没说）----
        # observe([]) 天然算"没有新信息"（空集合的差集为空）。
        if self.progress_detector.observe([]):
            # 这一轮没写 step，所以最终答案用 iteration+1
            return self._force_final_answer(system_prompt, messages, iteration + 1)
        if self.progress_detector.consecutive_no_progress > 0:
            messages.append({"role": "user", "content": NO_PROGRESS_HINT})
        return None

    def _force_final_answer(self, system_prompt: str, messages: list, step_number: int) -> Dict[str, Any]:
        """不带 tools 再调一次 LLM，强制它输出文本答案——别再空转烧钱了。

        Args:
            step_number: 这条最终答案要占用的 step 号，由调用方决定：
                - 工具轮之后调用：本轮的 tool_call 已占用 iteration+1，所以传 iteration+2；
                - 空响应轮之后调用：那一轮没写任何 step，所以传 iteration+1。
                传错就会出现 step 号重复（撞 UNIQUE）或空洞。
        """
        messages = self._maybe_compact_messages(system_prompt, messages)
        call_started_at = utc_now_ms()                 # 阶段 7-C：强制收尾也是一次真调用
        response = self.llm_client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system_prompt}] + messages,
            max_tokens=1024,
        )
        message = response.choices[0].message
        answer = message.content or "（模型在无工具模式下仍未给出内容）"
        input_tokens, output_tokens, cached_tokens = self._extract_usage_detail(response)

        self._save_step(
            iteration=step_number,
            step_type="final_answer",
            answer=answer,
            llm_message=message,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_tokens,
            started_at=call_started_at,
        )
        self.trajectory.append({
            "iteration": step_number,
            "type": "final_answer",
            "answer": answer,
        })
        self._notify_step(self.trajectory[-1])
        self._update_task_status("COMPLETED", answer)

        return {
            "success": True,
            "task_id": self.task_id,
            "answer": answer,
            "trajectory": self.trajectory,
            "iterations": step_number,
            "forced_final_answer": True,
        }

    def resume(self, task_id: str, *, claimed: bool = False) -> Dict[str, Any]:
        """断点续跑：从数据库恢复任务并继续执行（方案 A：重建完整 messages）

        Args:
            task_id: 要恢复的任务 ID
            claimed: 调用方（如 Worker）是否已通过 `claim_task` 原子抢占该任务。
                为 False 时，仅允许对 FAILED、审批通过后的 PENDING，或租约已过期的 RUNNING
                执行条件 UPDATE 并校验 rowcount == 1，避免抢走正在活跃执行的任务。

        Returns:
            执行结果
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        # 1. 读取任务信息
        cursor.execute("SELECT question, status, max_iterations FROM tasks WHERE id = ?", (task_id,))
        task_row = cursor.fetchone()
        if not task_row:
            conn.close()
            return {"success": False, "error": f"任务 {task_id} 不存在"}

        question, status, max_iterations = task_row

        if status == "COMPLETED":
            conn.close()
            return {"success": False, "error": "任务已完成，无需续跑"}
        
        if status == "CANCELLED":
            conn.close()
            return {
                "success": False,
                # 带上 status，和"暂停等审批"的返回值形状保持一致：
                # 调用方拿到的每种非成功结果，都能用一个字段判断原因
                "status": "CANCELLED",
                "task_id": task_id,
                "answer": "任务已取消",
                "trajectory": [],
                "iterations": 0,
                "cancelled": True,
}

        # BUDGET_EXCEEDED 也是终态（7-A-2）：已经被预算拦下的任务不该再续跑，
        # 返回形状照上面 CANCELLED 的写法，同样带上 status。
        if status == "BUDGET_EXCEEDED":
            conn.close()
            return {
                "success": False,
                "status": "BUDGET_EXCEEDED",
                "task_id": task_id,
                "answer": "任务已被预算拦下，无法续跑",
                "trajectory": [],
                "iterations": 0,
                "budget_exceeded": True,
            }

        # 2. 读取已完成的 steps（包含 llm_message_json）
        cursor.execute("""
            SELECT iteration, type, tool_name, tool_args, observation, llm_message_json
            FROM steps
            WHERE task_id = ?
            ORDER BY iteration
        """, (task_id,))
        completed_steps = cursor.fetchall()
        conn.close()

        # 3. 重建 messages 对话历史（从数据库里的 LLM 原始响应）
        self.task_id = task_id
        self.max_iterations = max_iterations

        system_prompt = self._build_system_prompt()
        messages = [{"role": "user", "content": question}]

        # 记录真正成功恢复的 iteration，不能用 completed_steps 的长度代替。
        restored_iterations = []
        restored_trajectory: List[Dict[str, Any]] = []

        for step in completed_steps:
            iteration, step_type, tool_name, tool_args_json, observation, llm_message_json = step

            # 审批步骤：把人类的决定注入上下文（用 user 消息 —— 这次审批的 tool_call
            # 没有 tool_call_id 可配对，硬塞 tool 消息会违反配对协议）
            if step_type == "approval_request":
                tool_args = json.loads(tool_args_json) if tool_args_json else {}
                approval_id = tool_args.get("approval_id")
                if not approval_id:
                    return {
                        "success": False,
                        "error": (
                            f"任务无法续跑：第 {iteration} 步缺少 approval_id，"
                            "这是迁移前的旧数据，请重新执行任务或补齐历史消息"
                        ),
                    }
                # 读取审批记录（假设有一个函数 get_approval_status(approval_id)）
                approval_status, human_reason = self._get_approval_status(approval_id)
                if approval_status == "APPROVED":
                    messages.append({
                        "role": "user",
                        "content": f"【人工审批】已批准。人类意见：{human_reason or '（无）'}"
                    })
                elif approval_status == "REJECTED":
                    messages.append({
                        "role": "user",
                        "content": f"【人工审批】被拒绝。理由：{human_reason or '（无）'}"
                    })
                else:
                    messages.append({
                        "role": "user",
                        "content": f"【人工审批】状态未知。请检查审批记录。"
                    })
                restored_trajectory.append({
                    "iteration": iteration,
                    "type": step_type,
                    "tool_name": tool_name,
                    "tool_args": tool_args,
                    "observation": observation
                })
                restored_iterations.append(iteration)
                continue

            # 缺少原始 assistant 消息时，无法安全重建 tool_call/tool_result 配对。
            if step_type == "tool_call" and not llm_message_json:
                return {
                    "success": False,
                    "error": (
                        f"任务无法续跑：第 {iteration} 步缺少 llm_message_json，"
                        "这是迁移前的旧数据，请重新执行任务或补齐历史消息"
                    ),
                }

            if step_type == "tool_call" and llm_message_json:
                # 从数据库恢复 LLM 的原始 message 对象
                llm_message_dict = json.loads(llm_message_json)

                # 重建 assistant 消息（完整的 LLM 响应，含 reasoning_content 等字段）
                messages.append({
                    "role": "assistant",
                    "content": llm_message_dict.get("content"),
                    "tool_calls": llm_message_dict.get("tool_calls")
                })

                # 重建 tool 消息：必须和 tool_calls **一一配对**。
                # 并行调用时 step 里的 observation 是 JSON 数组字符串，按顺序还原；
                # 单工具调用保持原样（向后兼容老数据）。
                tool_calls = llm_message_dict.get("tool_calls") or []
                if len(tool_calls) > 1:
                    observations = json.loads(observation)
                else:
                    observations = [observation]
                if tool_calls:
                    for tool_idx, (tool_call, tool_observation) in enumerate(zip(tool_calls, observations)):
                        model_observation, was_truncated = truncate_tool_output(
                            tool_observation,
                            self.max_tool_output_chars,
                            step=iteration,
                            tool_index=tool_idx,
                        )
                        if was_truncated:
                            self._has_truncated_output = True
                            self.truncation_count += 1
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tool_call.get("id"),
                            "content": model_observation,
                        })
                else:
                    model_observation, was_truncated = truncate_tool_output(
                        observation,
                        self.max_tool_output_chars,
                        step=iteration,
                        tool_index=0,
                    )
                    if was_truncated:
                        self._has_truncated_output = True
                        self.truncation_count += 1
                    messages.append({
                        "role": "tool",
                        "tool_call_id": f"call_{task_id}_{iteration}",
                        "content": model_observation,
                    })

                # 恢复 trajectory
                tool_args = json.loads(tool_args_json) if tool_args_json else {}
                restored_trajectory.append({
                    "iteration": iteration,
                    "type": step_type,
                    "tool_name": tool_name,
                    "tool_args": tool_args,
                    "observation": observation
                })

                restored_iterations.append(iteration)

        # 4. 条件抢占任务为 RUNNING（调用方未提前 claim_task 时）：
        #    只允许续跑 FAILED、审批通过后的 PENDING，或租约已过期的 RUNNING；
        #    正在被其他执行器活跃持有的 RUNNING 任务绝不能被抢走。
        if not claimed:
            conn = self._get_connection()
            try:
                cur = conn.execute(
                    "UPDATE tasks "
                    "SET status = 'RUNNING', lease_owner = NULL, lease_expires_at = NULL, "
                    "updated_at = datetime('now') "
                    "WHERE id = ? AND ("
                    "  status IN ('FAILED', 'PENDING') "
                    "  OR (status = 'RUNNING' AND lease_expires_at IS NOT NULL AND lease_expires_at < datetime('now'))"
                    ")",
                    (task_id,),
                )
                conn.commit()
                if cur.rowcount != 1:
                    return {
                        "success": False,
                        "status": "SKIPPED",
                        "task_id": task_id,
                        "error": "任务正在被其他执行器运行或当前状态不允许续跑",
                        "trajectory": [],
                        "iterations": 0,
                        "skipped": True,
                    }
            finally:
                conn.close()

        for item in restored_trajectory:
            self.trajectory.append(item)
            self._notify_step(item)

        # start_iteration 是 range() 使用的零基起点。
        start_iteration = max(restored_iterations, default=0)
        print(f"📍 从第 {start_iteration + 1} 轮继续（已完成 {len(completed_steps)} 步，messages 已重建）...")

        # 5. 继续循环
        try:
            for iteration in range(start_iteration, self.max_iterations):
                if self._is_stop_requested():
                    return {
                        "success": False,
                        "task_id": self.task_id,
                        "answer": "任务已取消",
                        "trajectory": self.trajectory,
                        "iterations": iteration,
                        "cancelled": True,
                    }
                # 闸门②（7-A-2）：和闸门①同一份判断，同样紧贴 create() 之前。
                # 少装这一处 → 审批批准后 resume 的那条路可以绕过整个预算。
                stopped = self._budget_guard(iteration)
                if stopped:
                    return stopped

                messages = self._maybe_compact_messages(system_prompt, messages)
                call_started_at = utc_now_ms()             # 阶段 7-C：续跑同样要记延迟
                response = self.llm_client.chat.completions.create(
                    model=self.model,
                    messages=[{"role": "system", "content": system_prompt}] + messages,
                    max_tokens=1024,
                    **self._tools_kwargs(),
                )
                message = response.choices[0].message
                usage = self._extract_usage_detail(response)      # 阶段 7-A + P1：续跑同样记账与缓存命中

                # 和 run() 走同一份逻辑：工具调用 / 直接回答 / 空响应 三合一
                # 必须传 self.task_id：run() 的入参 task_id 可能是 None
                # （调用方没传时，任务行是 _create_task 建的，id 记在 self.task_id）
                result = self._handle_llm_message(
                    message, messages, system_prompt, iteration, self.task_id, usage,
                    call_started_at,
                )
                if result is not None:
                    # resume() 的结果里额外带上"从第几轮续跑"，方便调用方观察
                    result["resumed_from"] = start_iteration
                    return result

            self._update_task_status("FAILED", "达到最大迭代次数")
            return {
                "success": False,
                "task_id": self.task_id,
                "answer": "达到最大迭代次数",
                "trajectory": self.trajectory,
                "iterations": self.max_iterations,
            }

        except Exception as e:
            self._update_task_status("FAILED", f"执行出错: {str(e)}")
            raise
