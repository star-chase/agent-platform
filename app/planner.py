import json
import time
from collections.abc import Sequence
from typing import Any

from app.agent_profiles import AgentProfile
from app.dag import DAG, DAGError


class PlannerError(ValueError):
    """Planner 输出无法转换为合法 DAG。"""


MAX_ALLOWED_REVISIONS = 5
VALID_ON_MAX_REVISIONS = frozenset({"fail", "approval"})


def plan_to_dag(plan: dict[str, Any], max_nodes: int = 10) -> DAG:
    """把 Planner 返回的节点 JSON 转成并校验 DAG（含 Phase 2 Critic–Revise 字段校验）。"""
    if not isinstance(plan, dict) or not isinstance(plan.get("nodes"), list):
        raise PlannerError("plan必须是字典,且plan['nodes']必须是列表")
    if len(plan["nodes"]) > max_nodes:
        raise PlannerError(f"节点数不能超过 {max_nodes}")
    dag = DAG()
    try:
        node_ids = set()
        for node in plan["nodes"]:
            if not isinstance(node, dict) or not isinstance(node.get("id"), str):
                raise PlannerError("每个节点必须有字符串 id")
            if node["id"] in node_ids:
                raise PlannerError(f"节点 id {node['id']} 重复")
            node_ids.add(node["id"])
            dag.add_node(node["id"], node)
        for node in plan["nodes"]:
            depends_on = node.get("depends_on", [])
            if not isinstance(depends_on, list) or not all(isinstance(item, str) for item in depends_on):
                raise PlannerError(f"节点 {node['id']} 的 depends_on 必须是字符串列表")
            for dependency in depends_on:
                dag.add_edge(dependency, node["id"])
        dag.validate()

        # Phase 2：校验 Critic–Revise 修订回边声明（主干 DAG 仍严格无环）
        for node in plan["nodes"]:
            node_id = node["id"]
            revise_target = node.get("revise_target")
            if revise_target is not None:
                if not isinstance(revise_target, str) or not revise_target.strip():
                    raise PlannerError(f"节点 {node_id} 的 revise_target 必须是非空字符串")
                if revise_target == node_id:
                    raise PlannerError(f"节点 {node_id} 的 revise_target 不能指向自身")
                if revise_target not in dag.nodes:
                    raise PlannerError(f"节点 {node_id} 的 revise_target 引用了不存在的节点：{revise_target}")
                if revise_target not in dag.ancestors(node_id):
                    raise PlannerError(
                        f"节点 {node_id} 的 revise_target '{revise_target}' 必须是其前置依赖（祖先节点）"
                    )
            if "max_revisions" in node and node["max_revisions"] is not None:
                mr = node["max_revisions"]
                if isinstance(mr, bool) or not isinstance(mr, int) or mr < 0 or mr > MAX_ALLOWED_REVISIONS:
                    raise PlannerError(
                        f"节点 {node_id} 的 max_revisions 必须是 0~{MAX_ALLOWED_REVISIONS} 的整数"
                    )
            if "on_max_revisions" in node and node["on_max_revisions"] is not None:
                omr = str(node["on_max_revisions"]).lower()
                if omr not in VALID_ON_MAX_REVISIONS:
                    raise PlannerError(
                        f"节点 {node_id} 的 on_max_revisions 只能是 'fail' 或 'approval'"
                    )
    except DAGError as error:
        raise PlannerError(str(error)) from error
    return dag


def extract_plan_from_tool_call(tool_call: Any) -> dict[str, Any]:
    """从 submit_plan 工具调用中提取计划 JSON。"""
    try:
        plan = json.loads(tool_call.function.arguments)
    except (TypeError, json.JSONDecodeError) as error:
        raise PlannerError("Planner 返回的 arguments 不是合法 JSON") from error
    if not isinstance(plan, dict):
        raise PlannerError("Planner 计划必须是 JSON 对象")
    return plan


def dag_to_plan(dag: DAG) -> dict[str, Any]:
    """把 DAG 对象还原成计划 JSON，用于落库。"""
    return {
        "nodes": [
            {**dag.nodes[node_id], "depends_on": sorted(dag.dependencies[node_id])}
            for node_id in dag.nodes
        ]
    }


DEFAULT_AGENT_TYPES: tuple[str, ...] = ("researcher", "analyst", "writer")


def build_submit_plan_tool(
    allowed_agent_types: Sequence[str] | None = None,
    *,
    max_nodes: int = 10,
) -> dict[str, Any]:
    """按当前领域的可用角色动态生成 submit_plan 工具契约（含 L2 黑板与 Critic–Revise 声明）。"""
    role_enum = list(allowed_agent_types) if allowed_agent_types else list(DEFAULT_AGENT_TYPES)
    role_list_text = " / ".join(f"'{r}'" for r in role_enum)
    return {
        "type": "function",
        "function": {
            "name": "submit_plan",
            "description": "提交任务拆解计划：把用户目标拆成若干有依赖关系的子任务节点",
            "parameters": {
                "type": "object",
                "properties": {
                    "nodes": {
                        "type": "array",
                        "description": f"子任务节点列表，最多 {max_nodes} 个",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "节点唯一标识，如 collect_market"},
                                "description": {"type": "string", "description": "这个子任务要干什么，会交给另一个 Agent 执行"},
                                "agent_type": {
                                    "type": "string",
                                    "description": f"执行者角色，只允许 {role_list_text}",
                                    "enum": role_enum,
                                },
                                "depends_on": {
                                    "type": "array",
                                    "description": "前置节点的 id 列表；没有依赖就传 []",
                                    "items": {"type": "string"},
                                },
                                "requires_approval": {
                                    "type": "boolean",
                                    "description": (
                                        "这一步是否必须先由人类批准才能执行。"
                                        "只对不可逆或对外的动作设 true：对外发布/发送、发邮件或消息、花钱、"
                                        "删除数据、写入外部系统。"
                                        "查询、分析、写作这类只读或可撤销的步骤不要设（省略即可）。"
                                    ),
                                },
                                "output_artifact_type": {
                                    "type": "string",
                                    "description": "可选：本节点写入 L2 共享黑板的产物类型标签",
                                },
                                "revise_target": {
                                    "type": "string",
                                    "description": (
                                        "可选：仅用于审校/合规节点。指定审校不通过（REVISE）时要打回重写的上游节点 id，"
                                        "必须是当前节点的前置依赖（祖先节点）。"
                                    ),
                                },
                                "max_revisions": {
                                    "type": "integer",
                                    "description": "可选：最大自动修订轮数（0~5，默认 2）",
                                },
                                "on_max_revisions": {
                                    "type": "string",
                                    "enum": ["fail", "approval"],
                                    "description": "可选：超过最大修订轮数后的处理（fail=直接失败，approval=升级人工审批）",
                                },
                            },
                            "required": ["id", "description", "agent_type", "depends_on"],
                        },
                    }
                },
                "required": ["nodes"],
            },
        },
    }


SUBMIT_PLAN_TOOL = build_submit_plan_tool()


PLANNER_SYSTEM_PROMPT = (
    "你是任务规划者。用户会给你一个复杂目标，请把它拆解成若干子任务节点，"
    "并调用 submit_plan 工具提交计划。\n"
    "规划规则：\n"
    "1. 每个节点是一个独立可执行的子任务，交给另一个 Agent 完成，所以 description 要写清楚。\n"
    "2. depends_on 只能引用本次计划里出现过的节点 id；没有先后关系的节点不要互相依赖，它们会被并行执行。\n"
    "3. 节点数不超过 10 个，不要为了凑数而拆分。\n"
    "4. 只对**不可逆或对外**的动作（对外发布/发送、发邮件或消息、花钱、删数据、写外部系统）"
    "把 requires_approval 设为 true；查询、分析、写作等步骤不要设置它。\n"
    "5. 只通过 submit_plan 提交，不要用普通文本回答。"
)


def build_planner_system_prompt(
    *,
    profiles: dict[str, AgentProfile] | None = None,
    domain_instructions: str | None = None,
) -> str:
    """按领域角色档案与业务规则动态组装 Planner 系统提示词。"""
    if not profiles and not domain_instructions:
        return PLANNER_SYSTEM_PROMPT

    sections = [PLANNER_SYSTEM_PROMPT]
    if profiles:
        role_lines = ["\n当前领域可用执行角色与能力边界："]
        for name, profile in profiles.items():
            tools_desc = ", ".join(profile.tools) if profile.tools else "无业务工具（仅基于上游与黑板组织内容）"
            first_line = profile.system_prompt.strip().splitlines()[0][:120]
            role_lines.append(f"- `{name}`（工具：{tools_desc}）：{first_line}")
        role_lines.append(
            "如果任务包含合规/质量审校环节，可为审校节点声明 `revise_target` 指向待修订的上游写作节点，"
            "并设 `max_revisions`（通常 2）与 `on_max_revisions`。"
        )
        sections.append("\n".join(role_lines))
    if domain_instructions:
        sections.append(f"\n领域专属规划约束：\n{domain_instructions.strip()}")
    return "\n".join(sections)


class PlannerAgent:
    """把用户目标拆解成 DAG 的规划者 Agent。"""

    def __init__(
        self,
        llm_client,
        model: str | None = "deepseek-v4-flash",
        max_attempts: int = 3,
        max_nodes: int = 10,
        *,
        role: str = "planner",
        tier: str = "reasoning",
        max_tokens: int | None = 2048,
        allowed_agent_types: Sequence[str] | None = None,
        profiles: dict[str, AgentProfile] | None = None,
        domain_instructions: str | None = None,
    ):
        self.llm_client = llm_client
        self.model = model
        self.max_attempts = max_attempts
        self.max_nodes = max_nodes
        self.role = role
        self.tier = tier
        self.max_tokens = max_tokens
        effective_roles = (
            list(allowed_agent_types)
            if allowed_agent_types is not None
            else (list(profiles.keys()) if profiles else None)
        )
        self.submit_plan_tool = (
            build_submit_plan_tool(effective_roles, max_nodes=max_nodes)
            if effective_roles is not None or max_nodes != 10
            else SUBMIT_PLAN_TOOL
        )
        self.system_prompt = build_planner_system_prompt(
            profiles=profiles,
            domain_instructions=domain_instructions,
        )
        self.last_error: str | None = None
        self.last_usage: dict[str, Any] = {
            "input_tokens": 0,
            "output_tokens": 0,
            "attempts": 0,
            "duration_ms": 0,
            "model": model,
            "provider": None,
        }

    @staticmethod
    def _extract_usage(response: Any) -> tuple[int, int]:
        usage = getattr(response, "usage", None)
        if usage is None:
            return 0, 0
        return (
            int(getattr(usage, "prompt_tokens", 0) or 0),
            int(getattr(usage, "completion_tokens", 0) or 0),
        )

    def _call_llm(self, messages: list[Any]) -> Any:
        full_messages = [{"role": "system", "content": self.system_prompt}] + messages
        if hasattr(self.llm_client, "complete"):
            return self.llm_client.complete(
                messages=full_messages,
                tools=[self.submit_plan_tool],
                tool_choice="auto",
                role=self.role,
                tier=self.tier,
                override_model=self.model,
                max_tokens=self.max_tokens,
            )
        return self.llm_client.chat.completions.create(
            model=self.model or "deepseek-v4-flash",
            messages=full_messages,
            tools=[self.submit_plan_tool],
            tool_choice="auto",
            max_tokens=self.max_tokens or 2048,
        )

    def _find_submit_plan_call(self, message: Any) -> Any | None:
        """在 LLM 返回的 message.tool_calls 里找名为 submit_plan 的那个调用。"""
        for tool_call in message.tool_calls or []:
            if tool_call.function.name == "submit_plan":
                return tool_call
        return None

    def plan(self, goal: str) -> DAG:
        """把目标拆成 DAG；校验失败就把错误喂回给 LLM 重试，最多 max_attempts 次。"""
        messages = [{"role": "user", "content": goal}]
        self.last_error = None
        total_in = 0
        total_out = 0
        attempts = 0
        actual_model = self.model
        actual_provider = None
        started = time.perf_counter()
        self.last_usage = {
            "input_tokens": 0,
            "output_tokens": 0,
            "attempts": 0,
            "duration_ms": 0,
            "model": self.model,
            "provider": None,
        }
        try:
            for _ in range(self.max_attempts):
                attempts += 1
                response = self._call_llm(messages)
                in_tok, out_tok = self._extract_usage(response)
                total_in += in_tok
                total_out += out_tok
                if getattr(response, "model", None):
                    actual_model = response.model
                if getattr(response, "provider", None):
                    actual_provider = response.provider

                message = response.choices[0].message
                tool_call = self._find_submit_plan_call(message)
                if tool_call is not None:
                    try:
                        return plan_to_dag(extract_plan_from_tool_call(tool_call), self.max_nodes)
                    except PlannerError as error:
                        feedback = f"你的计划不合法：{error}。请修正后重新调用 submit_plan。"
                else:
                    feedback = "你没有调用 submit_plan 工具，请只通过 submit_plan 提交计划。"
                self.last_error = feedback
                messages.append(message)
                if tool_call is not None:
                    messages.append({"role": "tool", "tool_call_id": tool_call.id, "content": feedback})
                else:
                    messages.append({"role": "user", "content": feedback})
            raise PlannerError(f"Planner 连续 {self.max_attempts} 次没有给出合法计划：{self.last_error}")
        finally:
            self.last_usage = {
                "input_tokens": total_in,
                "output_tokens": total_out,
                "attempts": attempts,
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "model": actual_model,
                "provider": actual_provider,
            }
