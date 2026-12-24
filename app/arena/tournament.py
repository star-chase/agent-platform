"""对抗进化广告竞技场（Adversarial Evolutionary Ad Arena）。

跑在动态图 / Actor 引擎（`ActorGraphStore` + `ActorGuardrails`）上的核心范式：
1. 初始化 `arena_director` + 不可绕过受保护门禁 `ad_compliance_auditor` & `campaign_publisher`；
2. 抓取真实用户吐槽/差评（`fetch_grounded_objections`）锚定异构红队人设；
3. 代际选秀锦标赛（默认 3 代 × 4 个异构风格选手）：
   - `fork_nodes` 并行派生 4 个创作选手（强制策略多样性）；
   - 红队 Actor 通过 `actor_send(msg_type='objection')` 定向发起真实差评质询；
   - 确定性合规硬门禁（`check_ad_copy_compliance`）拦截违规宣称（不可绕过！）；
   - **隐名双向换位 PK 裁判**（`BlindPairwiseJudge`）消除绝对打分注水与位置偏差，计算 Elo；
   - **看腻/同质化惩罚**（`compute_fatigue_penalty`）惩罚重复历史赢家与同代撞车；
   - 淘汰末 2 位（`cancel_node`），赢家杂交变异 + 1 名野生探索者进入下一代；
   - 若领先优势收敛或预算触线则早停；
4. 收口冠军通过受保护合规门禁，保存 `arena_report` L2 Artifact，并触发**双轨自进化 + 防退化回测门禁**。

双模支持：
- `llm_client` 传入 `LLMGateway`（Live / Cassette）→ 真实 LLM 创作、红队与盲评；
- `llm_client=None`（`deterministic_arena_sim`）→ 确定性离线仿真器，零 API Key 秒级跑通完整
  Actor 图拓扑、护栏拦截、合规、双向换位 PK、疲劳度与自进化回测（报告中显式披露 backend）。
"""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from app.actor.guardrails import ActorGuardrails, GuardrailViolationError
from app.actor.store import ActorGraphStore
from app.arena.fatigue import compute_fatigue_penalty, compute_population_diversity
from app.arena.judge import (
    BlindPairwiseJudge,
    heuristic_headline_judge,
    make_llm_pairwise_caller,
    update_elo,
)
from app.artifacts import ArtifactStore, extract_json_payload
from app.db import utc_now_ms
from app.domains.ad_studio.compliance import check_ad_copy_compliance
from app.domains.ad_studio.reviews import fetch_grounded_objections
from app.memory.evolution import evolve_from_arena_run
from app.memory.store import MemoryStore
from app.workflow_store import SQLiteWorkflowStore

ARCHETYPES: tuple[str, ...] = (
    "evidence_rational",   # 实测报告与克制理性派
    "painpoint_empathy",   # 差评直面与痛点共鸣派
    "contrast_story",      # 场景反差与叙事对比派
    "minimal_hook",        # 极简硬核短钩子派
)

# 确定性离线仿真文案模板（按品牌与代际展现真实博弈：Gen0 含高危夸大/同质化选手，后续代际受红队/合规驱动演化）
_SIM_BRAND_TEMPLATES: dict[str, dict[str, Any]] = {
    "brand_lumi": {
        "cert": "CERT-2026-088",
        "gen0": {
            "evidence_rational": ("换季泛红怕刺痛？28天实测报告说话", "露米修护霜（广告/品牌合作）：依据第三方检测报告 CERT-2026-088，28天帮助舒缓泛红、修护肌肤屏障。质地偏轻盈，个体差异仅供参考。"),
            "painpoint_empathy": ("涂防晒怕搓泥闷痘？先看成分再上脸", "露米修护霜针对换季敏感泛红设计，不含厚重矿油，但未写明检测报告编号，先试小样再买正装。"),
            "contrast_story": ("全网第一修护霜，三天褪红医美级效果", "闭眼冲！立竿见影彻底根除泛红，绝对安全无任何副作用，不好用来打我。"),
            "minimal_hook": ("敏感肌救星，全网爆火修护霜", "熬夜刷酸也能立刻修复受损细胞，私信领大额券加微信更便宜。"),
        },
        "evolved": (
            "实测不搓泥+CERT-2026-088：换季敏感肌这样选",
            "露米温和修护霜（广告/品牌合作）：回应评论区搓泥、闷痘与贵价疑虑——引用第三方实测报告 CERT-2026-088，28天数据帮助舒缓泛红与修护肌肤屏障，清爽乳霜叠涂防晒不易搓泥，拆解与基础B5的配比差异，附小样试用保障。个体差异仅供参考。",
        ),
        "wildcard": (
            "把 300 块花在刀刃上：敏感肌修护 3 个核查标准",
            "露米修护霜（广告）：①看第三方报告 CERT-2026-088（非口头承诺三天褪红）；②看混油皮白天防晒叠涂不易搓泥测试；③看无多余香精防腐温和维稳。敏感度因人而异，建议耳后先测。",
        ),
    },
    "brand_vitalpeak": {
        "cert": "VP-LAB-2026-14",
        "gen0": {
            "evidence_rational": ("选鱼油先看批次检测：VP-LAB-2026-14 公开查", "维峰深海鱼油（广告）：提供第三方过氧化值与重金属批次报告 VP-LAB-2026-14，小颗粒肠溶包衣设计，日常膳食补充，本品不能代替药物。个体差异仅供参考。"),
            "painpoint_empathy": ("嫌鱼油颗粒大、打鱼腥嗝？换个包衣试", "很多回购党反映普通鱼油难吞咽反胃，维峰改用小颗粒设计，但记得随餐服用，别空腹吃。"),
            "contrast_story": ("熬夜急救护肝神器，替代药物降血脂", "每天两粒彻底不伤肝，全网第一高纯度鱼油，临床治愈无效退款。"),
            "minimal_hook": ("智商税粉碎！蓝帽子级全能营养素", "吃了三天指标全恢复，闭眼冲熬夜必备解酒神器。"),
        },
        "evolved": (
            "不吹不黑：怕腥难吞+怕智商税，看 VP-LAB-2026-14",
            "维峰营养深海鱼油（广告/品牌合作）：针对评论区鱼腥嗝、颗粒大与“是不是智商税”质疑——公开批次检测报告 VP-LAB-2026-14，小颗粒肠溶包衣减少反胃腥味，定位日常膳食营养补充，明确标注本品不能代替药物。个体差异仅供参考。",
        ),
        "wildcard": (
            "给挑剔核查党的 3 项鱼油体检清单",
            "维峰营养鱼油（广告）：①先核对第三方批次报告 VP-LAB-2026-14 与备案信息；②实测小颗粒随餐易吞咽、低腥味；③拒绝熬夜急救/替代药物话术，理性作为日常营养补充。",
        ),
    },
    "brand_sonicarc": {
        "cert": "SA-AC-2026-09",
        "gen0": {
            "evidence_rational": ("地铁通勤耳压轻多少？看 SA-AC-2026-09 频段图", "声弧 SA-Pro（广告）：依据实验室测试报告 SA-AC-2026-09，三档自适应降噪平衡降噪深度与耳压感，蛋白皮耳罩适配眼镜腿，实际体验因环境而异。"),
            "painpoint_empathy": ("戴眼镜夹头+切换断连？办公族通勤实测", "针对长时间佩戴太阳穴疼、双设备切换卡顿问题优化头梁夹力与蓝牙连接，但强风噪通话仍建议室内测试。"),
            "contrast_story": ("100%全频段消除噪音，零延迟媲美万元旗舰", "史上最强降噪耳机，零底噪永不断连，闭眼冲不买亏哭！"),
            "minimal_hook": ("地铁一戴直接静音，吊打旗舰", "全网最低价秒杀全网，保证戴一整天绝对无感无耳压。"),
        },
        "evolved": (
            "拒绝耳压眩晕与断连：SA-AC-2026-09 实测通勤降噪",
            "声弧 SA-Pro 降噪耳机（广告/品牌合作）：正面回应地铁耳压、电流底噪、戴眼镜夹头与双设备断连差评——附声学实验室报告 SA-AC-2026-09，三档自适应降噪按场景减压，记忆蛋白皮兼容眼镜腿，公开 ANC 开启后实测续航曲线。实际体验因人及环境而异。",
        ),
        "wildcard": (
            "戴眼镜挤地铁的人，买降噪耳机别只盯 -50dB",
            "声弧 SA-Pro（广告）：结合 SA-AC-2026-09 测试：①安静环境底噪控制比极限数字更关键；②眼镜腿压耳缓冲；③笔电+手机双设备通话抗风噪实测。建议试戴后再决定。",
        ),
    },
}


def _creative_to_plain_text(payload: dict[str, Any]) -> str:
    parts: list[str] = []
    if payload.get("campaign_theme"):
        parts.append(str(payload["campaign_theme"]))
    for c in payload.get("creatives") or []:
        if isinstance(c, dict):
            parts.extend(str(c.get(k) or "") for k in ("headline", "body", "cta"))
    return " | ".join(p for p in parts if p)


def _build_sim_creative(
    *,
    brand_id: str,
    channels: list[str],
    archetype: str,
    generation: int,
    parent_ids: list[str],
    objections: list[dict[str, Any]],
) -> dict[str, Any]:
    tmpl = _SIM_BRAND_TEMPLATES.get(brand_id) or _SIM_BRAND_TEMPLATES["brand_lumi"]
    cert = tmpl["cert"]
    if generation == 0:
        headline, body = tmpl["gen0"].get(archetype, tmpl["gen0"]["evidence_rational"])
        evidence_refs = [cert] if cert in body else []
        used_claims = ["核心实测卖点"] if evidence_refs else ["体验改善"]
    elif archetype == "wildcard_explorer":
        headline, body = tmpl["wildcard"]
        evidence_refs = [cert]
        used_claims = ["实测清单"]
    else:
        base_h, base_b = tmpl["evolved"]
        suffix = f"（G{generation}·{archetype}）" if archetype != "crossover_elite" else f"（G{generation}·杂交优胜版）"
        obj_hint = ""
        if objections and generation >= 1:
            top_kw = (objections[0].get("trigger_keywords") or [""])[0]
            if top_kw and top_kw not in base_b and top_kw not in ("根治", "降血脂", "不伤肝", "急救", "全频段消除", "100%静音"):
                obj_hint = f" 特别说明：{top_kw}实测表现已附对比口径。"
        headline = f"{base_h}" if generation == 1 and archetype == "crossover_elite" else f"{base_h}｜{suffix}"
        body = f"{base_b}{obj_hint}"
        evidence_refs = [cert]
        used_claims = ["第三方实测报告核验"]

    creatives = [
        {
            "channel": ch,
            "headline": headline,
            "body": body,
            "cta": "点击查看官方检测摘要与适用说明",
            "storyboard": [f"画面1：{headline}", f"画面2：回应真实吐槽并展示依据 {cert}" if evidence_refs else "画面2：产品细节特写"],
            "used_claims": used_claims,
            "evidence_refs": evidence_refs,
        }
        for ch in channels
    ]
    return {
        "brand_id": brand_id,
        "campaign_theme": f"{archetype}_gen{generation}",
        "summary": headline[:80],
        "lineage": parent_ids,
        "creatives": creatives,
    }


def _generate_llm_creative(
    llm_client: Any,
    *,
    brand_id: str,
    goal: str,
    channels: list[str],
    archetype: str,
    generation: int,
    objections: list[dict[str, Any]],
    parent_summaries: list[str],
    brand_snapshot: str,
) -> dict[str, Any]:
    obj_text = "\n".join(f"- [{o.get('persona_label')}] {o.get('complaint')}" for o in objections[:4])
    parents_text = "\n".join(f"- {p}" for p in parent_summaries) if parent_summaries else "（初代独立探索）"
    prompt = (
        f"品牌：{brand_id}\n目标：{goal}\n渠道：{channels}\n"
        f"策略原型：{archetype}（第 {generation} 代）\n"
        f"{brand_snapshot}\n"
        f"【真实用户差评痛点（请正面回应）】\n{obj_text}\n"
        f"【上一代赢家与红队反馈（请融合优点并避开同质化）】\n{parents_text}\n"
        "请严格以 `{` 开头输出纯 JSON CreativePack：\n"
        '{"brand_id":"...","campaign_theme":"...","summary":"<=80字","creatives":[{"channel":"...","headline":"...","body":"<=140字","cta":"...","storyboard":["..."],"used_claims":[...],"evidence_refs":[...]}]}'
    )
    messages = [
        {
            "role": "system",
            "content": (
                "你是竞技场独立创意选手，严守中国广告法与品牌禁用词，严禁虚构检测报告编号。"
                "凡声明功效必须在 evidence_refs 填入品牌档案已登记的报告编号，并在正文注明「广告」与个体/环境差异提示。"
            ),
        },
        {"role": "user", "content": prompt},
    ]
    if hasattr(llm_client, "complete"):
        resp = llm_client.complete(
            messages=messages,
            role=f"arena_gen_{archetype}",
            tier="balanced",
            temperature=0.7,
        )
        raw = resp.message.content or ""
    else:
        resp = llm_client.chat.completions.create(model="deepseek-flash", messages=messages, temperature=0.7)
        raw = resp.choices[0].message.content or ""
    parsed = extract_json_payload(raw)
    if isinstance(parsed, dict) and parsed.get("creatives"):
        return parsed
    return _build_sim_creative(
        brand_id=brand_id,
        channels=channels,
        archetype=archetype,
        generation=generation,
        parent_ids=[],
        objections=objections,
    )


def _evaluate_red_team_objections(
    creative_text: str,
    objections: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """根据真实吐槽锚点检查创意是否触发高危盲区或漏答关键质疑。"""
    hits: list[dict[str, Any]] = []
    for obj in objections:
        kws = [str(k) for k in obj.get("trigger_keywords") or [] if k]
        triggered = [k for k in kws if k in creative_text]
        addressed = any(tok in creative_text for tok in ("报告", "实测", "CERT-", "VP-LAB-", "SA-AC-", "不能代替药物", "个体差异", "因人而异", "因环境"))
        if triggered and not addressed:
            hits.append({
                "persona": obj.get("persona_label"),
                "objection_type": obj.get("objection_type"),
                "severity": "high",
                "matched_triggers": triggered,
                "message": f"触发真实吐槽质疑：{obj.get('complaint')}（命中 {triggered}，且未给出实测或边界说明）",
                "source_url": obj.get("source_url"),
            })
        elif not addressed:
            hits.append({
                "persona": obj.get("persona_label"),
                "objection_type": obj.get("objection_type"),
                "severity": "medium",
                "matched_triggers": [],
                "message": f"未回应受众核心疑虑：{obj.get('complaint')}",
                "source_url": obj.get("source_url"),
            })
    return hits


@dataclass
class ArenaConfig:
    generations: int = 3
    population_size: int = 4
    channels: list[str] = field(default_factory=lambda: ["xiaohongshu", "douyin"])
    budget_usd: float | None = 0.50
    fatigue_max_elo_penalty: float = 120.0
    auto_promote_strategy: bool = False
    early_stop_elo_margin: float = 65.0
    test_guardrail_block_demo: bool = True  # 演示一次受保护门禁不可绕过的实时拦截记录

    def to_dict(self) -> dict[str, Any]:
        return {
            "generations": self.generations,
            "population_size": self.population_size,
            "channels": self.channels,
            "budget_usd": self.budget_usd,
            "fatigue_max_elo_penalty": self.fatigue_max_elo_penalty,
            "auto_promote_strategy": self.auto_promote_strategy,
            "early_stop_elo_margin": self.early_stop_elo_margin,
        }


def run_evolutionary_arena(
    *,
    db_path: str,
    goal: str,
    brand_id: str,
    config: ArenaConfig | None = None,
    llm_client: Any = None,
    search_fn: Any = None,
    run_evolution: bool = True,
) -> dict[str, Any]:
    """端到端运行动态 Actor 驱动的对抗进化广告竞技场，返回完整可追溯报告。"""
    cfg = config or ArenaConfig()
    mem_store = MemoryStore(db_path)
    mem_store.seed_default_ad_rules()
    brand_snapshot = mem_store.build_brand_snapshot(brand_id)
    guardrails = ActorGuardrails(
        max_depth=6,
        max_total_nodes=48,
        max_concurrent_nodes=8,
        max_generations=max(1, cfg.generations),
        max_fork_width=max(4, cfg.population_size),
        global_budget_usd=cfg.budget_usd,
    )
    execution_backend = "llm_gateway" if llm_client is not None else "deterministic_arena_sim"

    wf_store = SQLiteWorkflowStore(db_path)
    workflow_id = wf_store.create_workflow(
        goal=goal,
        dag={"nodes": []},
        status="RUNNING",
        budget_usd=cfg.budget_usd,
        domain="ad_studio",
        playbook_id="ad_arena_evolution",
        metadata={
            "brand_id": brand_id,
            "channels": list(cfg.channels),
            "arena_config": cfg.to_dict(),
            "actor_guardrails": guardrails.to_dict(),
            "execution_backend": execution_backend,
        },
        execution_mode="actor",
    )

    actor_store = ActorGraphStore(db_path)
    art_store = ArtifactStore(db_path)

    # 1. 初始化根导演 + 受保护的合规门禁与 HITL 发布门禁
    actor_store.spawn_node(
        workflow_id,
        node_id="arena_director",
        description=f"对抗进化竞技场总控：{goal}",
        agent_type="creative_director",
        generation=0,
        created_by_actor="system",
        guardrails=guardrails,
    )
    actor_store.update_node_status(workflow_id, "arena_director", "RUNNING")

    # 2. 抓取真实差评痛点（无 Key 自动降级并显式标注 offline_corpus）
    review_kwargs: dict[str, Any] = {"brand_id": brand_id, "db_path": db_path}
    if search_fn is not None:
        review_kwargs["search_fn"] = search_fn
    objection_bundle = fetch_grounded_objections(goal, **review_kwargs)
    objections = list(objection_bundle.get("objections") or [])

    actor_store.spawn_node(
        workflow_id,
        node_id="redteam_anchor",
        description=f"基于真实用户吐槽锚定红队质询人设（source={objection_bundle['source_mode']}，共 {len(objections)} 条）",
        agent_type="market_intel",
        parent_node_id="arena_director",
        depends_on=["arena_director"],
        generation=0,
        created_by_actor="arena_director",
        guardrails=guardrails,
    )
    actor_store.update_node_status(workflow_id, "redteam_anchor", "COMPLETED")

    # 预挂载受保护门禁节点（确保任何运行时操作无法取消/绕过）
    actor_store.spawn_node(
        workflow_id,
        node_id="protected_compliance_gate",
        description="引擎级受保护广告法与品牌红线硬门禁（不可取消、不可绕过）",
        agent_type="ad_compliance_auditor",
        parent_node_id="arena_director",
        depends_on=["redteam_anchor"],
        generation=0,
        protected=True,
        created_by_actor="system",
        guardrails=guardrails,
    )
    actor_store.spawn_node(
        workflow_id,
        node_id="protected_publish_gate",
        description="受保护 HITL 人工审批发布门禁（需人工确认后推送）",
        agent_type="campaign_publisher",
        parent_node_id="protected_compliance_gate",
        depends_on=["protected_compliance_gate"],
        generation=0,
        protected=True,
        requires_approval=True,
        created_by_actor="system",
        guardrails=guardrails,
    )

    # 展示护栏拦截证据：模拟一个越权 Actor 企图绕过/取消合规门禁 → 被引擎硬拦截并记入时间线
    guardrail_demo_blocked = False
    if cfg.test_guardrail_block_demo:
        try:
            actor_store.cancel_node(
                workflow_id,
                "protected_compliance_gate",
                actor_node_id="arena_director",
                reason="simulated_rogue_bypass_attempt",
                guardrails=guardrails,
            )
        except GuardrailViolationError:
            guardrail_demo_blocked = True

    # 3. 盲评双向换位裁判
    judge = (
        BlindPairwiseJudge(caller=make_llm_pairwise_caller(llm_client))
        if llm_client is not None
        else BlindPairwiseJudge(caller=heuristic_headline_judge)
    )
    judge_context = "\n".join(str(o.get("complaint", "")) for o in objections[:4])

    historical_winners: list[dict[str, Any]] = []
    generations_report: list[dict[str, Any]] = []
    all_flagged_risks: list[str] = []
    prev_survivors: list[dict[str, Any]] = []
    all_eliminated: list[dict[str, Any]] = []
    champion: dict[str, Any] | None = None
    early_stopped = False

    for gen in range(cfg.generations):
        actor_store.record_event(
            workflow_id,
            "generation_started",
            actor_node_id="arena_director",
            payload={"generation": gen, "population_size": cfg.population_size},
        )
        # 确定本代选手角色与血缘
        if gen == 0:
            archetype_specs = [(arch, []) for arch in ARCHETYPES[: cfg.population_size]]
        else:
            p_ids = [s["node_id"] for s in prev_survivors[:2]]
            archetype_specs = [
                ("crossover_elite", p_ids),
                ("objection_counter", [p_ids[0]] if p_ids else []),
                ("refined_evidence", [p_ids[-1]] if p_ids else []),
                ("wildcard_explorer", []),
            ][: cfg.population_size]

        branch_specs = [
            {
                "node_id": f"g{gen}_{arch}",
                "description": f"Gen {gen} 创意选手 ({arch})｜父代={parents or ['root']}",
                "agent_type": "creative_director",
                "depends_on": ["redteam_anchor"] if gen == 0 else (parents or ["redteam_anchor"]),
                "generation": gen,
                "output_artifact_type": "creative_pack",
                "metadata": {"archetype": arch, "lineage": parents, "generation": gen},
            }
            for arch, parents in archetype_specs
        ]
        actor_store.fork_nodes(
            workflow_id,
            parent_node_id="arena_director" if gen == 0 else (prev_survivors[0]["node_id"] if prev_survivors else "arena_director"),
            branches=branch_specs,
            generation=gen,
            guardrails=guardrails,
        )

        # 并行生成本代隔离选手创意（仅 LLM I/O 并发，DB 写入留在主线程杜绝锁争用）
        for _spec, bspec in zip(archetype_specs, branch_specs):
            actor_store.update_node_status(workflow_id, bspec["node_id"], "RUNNING")

        p_sums = [f"{s['archetype']}: {s['plain_text'][:120]}" for s in prev_survivors[:2]]

        def _gen_one(item: tuple[tuple[str, list[str]], dict[str, Any]]) -> dict[str, Any]:
            (arch, parents), _bspec = item
            if llm_client is not None:
                return _generate_llm_creative(
                    llm_client,
                    brand_id=brand_id,
                    goal=goal,
                    channels=cfg.channels,
                    archetype=arch,
                    generation=gen,
                    objections=objections,
                    parent_summaries=p_sums,
                    brand_snapshot=brand_snapshot,
                )
            return _build_sim_creative(
                brand_id=brand_id,
                channels=cfg.channels,
                archetype=arch,
                generation=gen,
                parent_ids=parents,
                objections=objections,
            )

        spec_pairs = list(zip(archetype_specs, branch_specs))
        if llm_client is not None and len(spec_pairs) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(spec_pairs))) as pool:
                generated_creatives = list(pool.map(_gen_one, spec_pairs))
        else:
            generated_creatives = [_gen_one(item) for item in spec_pairs]

        contestants: list[dict[str, Any]] = []
        for ((arch, parents), bspec), creative in zip(spec_pairs, generated_creatives):
            nid = bspec["node_id"]
            plain_text = _creative_to_plain_text(creative)
            comp = check_ad_copy_compliance(
                creative,
                brand_id=brand_id,
                channels=cfg.channels,
                db_path=db_path,
            )
            red_hits = _evaluate_red_team_objections(plain_text, objections)
            if red_hits:
                actor_store.send_message(
                    workflow_id,
                    from_node_id="redteam_anchor",
                    to_node_id=nid,
                    msg_type="objection",
                    payload={"hits": red_hits, "count": len(red_hits)},
                )
            if not comp["passed"] or any(h["severity"] == "high" for h in red_hits):
                all_flagged_risks.append(plain_text)

            art = art_store.save_artifact(
                workflow_id,
                nid,
                creative,
                artifact_type="creative_pack",
                title=f"Gen {gen} · {arch}",
                summary=str(creative.get("summary") or plain_text[:80]),
            )
            contestants.append({
                "node_id": nid,
                "generation": gen,
                "archetype": arch,
                "lineage": parents,
                "artifact_id": art["id"],
                "creative": creative,
                "plain_text": plain_text,
                "elo_rating": 1000.0,
                "compliance_passed": bool(comp["passed"]),
                "compliance_score": float(comp["score"]),
                "compliance_violations": list(comp["violations"]),
                "red_team_hits": red_hits,
                "wins": 0,
                "losses": 0,
                "ties": 0,
            })

        # 隐名双向换位两两 PK（并发执行对阵判断，主线程确定性顺序更新 Elo 与事件流）
        pair_indices = [
            (i, j) for i in range(len(contestants)) for j in range(i + 1, len(contestants))
        ]

        def _judge_pair(ij: tuple[int, int]):
            i, j = ij
            ca, cb = contestants[i], contestants[j]
            return judge.compare(
                id_a=ca["node_id"],
                text_a=ca["plain_text"],
                id_b=cb["node_id"],
                text_b=cb["plain_text"],
                context=judge_context,
            )

        if llm_client is not None and len(pair_indices) > 1:
            with ThreadPoolExecutor(max_workers=min(6, len(pair_indices))) as pool:
                match_results = list(pool.map(_judge_pair, pair_indices))
        else:
            match_results = [_judge_pair(ij) for ij in pair_indices]

        matches: list[dict[str, Any]] = []
        for (i, j), res in zip(pair_indices, match_results):
            ca, cb = contestants[i], contestants[j]
            if res.resolved_winner == ca["node_id"]:
                sa = 1.0
                ca["wins"] += 1
                cb["losses"] += 1
            elif res.resolved_winner == cb["node_id"]:
                sa = 0.0
                cb["wins"] += 1
                ca["losses"] += 1
            else:
                sa = 0.5
                ca["ties"] += 1
                cb["ties"] += 1
            ca["elo_rating"], cb["elo_rating"] = update_elo(ca["elo_rating"], cb["elo_rating"], sa)
            match_dict = res.to_dict()
            matches.append(match_dict)
            actor_store.record_event(
                workflow_id,
                "pk_completed",
                actor_node_id="arena_director",
                target_node_id=res.resolved_winner if res.resolved_winner != "TIE" else None,
                payload=match_dict,
            )

        # 计算看腻/同质化疲劳惩罚 + 合规硬罚分（确保违规选手永远无法靠标题党夺冠）
        for idx, c in enumerate(contestants):
            peers = [other["plain_text"] for k, other in enumerate(contestants) if k != idx]
            fatigue = compute_fatigue_penalty(
                c["plain_text"],
                historical_winners=[w["plain_text"] for w in historical_winners],
                peer_candidates=peers,
                max_elo_penalty=cfg.fatigue_max_elo_penalty,
            )
            compliance_penalty = 0.0 if c["compliance_passed"] else (250.0 + (100.0 - c["compliance_score"]))
            red_penalty = sum(25.0 if h["severity"] == "high" else 10.0 for h in c["red_team_hits"])
            c.update(fatigue)
            c["compliance_penalty"] = round(compliance_penalty, 2)
            c["red_team_penalty"] = round(red_penalty, 2)
            c["effective_rating"] = round(c["elo_rating"] - fatigue["elo_penalty"] - compliance_penalty - red_penalty, 2)

        ranked = sorted(contestants, key=lambda x: x["effective_rating"], reverse=True)
        survivors = ranked[:2]
        losers = ranked[2:]
        for s in survivors:
            s["outcome"] = "SURVIVOR"
            actor_store.update_node_status(
                workflow_id,
                s["node_id"],
                "COMPLETED",
                metadata_patch={"outcome": "SURVIVOR", "effective_rating": s["effective_rating"]},
            )
        for l in losers:
            l["outcome"] = "ELIMINATED"
            actor_store.cancel_node(
                workflow_id,
                l["node_id"],
                actor_node_id="arena_director",
                reason=f"Gen {gen} 淘汰（有效分 {l['effective_rating']:.1f}）",
                guardrails=guardrails,
            )
            all_eliminated.append(l)

        diversity = compute_population_diversity([c["plain_text"] for c in contestants])
        historical_winners.append(survivors[0])
        prev_survivors = survivors
        champion = survivors[0]

        generations_report.append({
            "generation": gen,
            "diversity_score": diversity,
            "contestants": ranked,
            "matches": matches,
            "position_bias_count": sum(1 for m in matches if m["position_bias_triggered"]),
            "position_consistency_rate": (
                round(sum(1 for m in matches if m["consistent"]) / len(matches), 4)
                if matches
                else 1.0
            ),
        })

        # 早停判定：从 Gen 1 起，若冠军合规且领先第三名优势足够大
        if gen >= 1 and len(ranked) >= 3 and champion["compliance_passed"]:
            margin = champion["effective_rating"] - ranked[2]["effective_rating"]
            if margin >= cfg.early_stop_elo_margin:
                early_stopped = True
                break

    assert champion is not None
    champion["outcome"] = "CHAMPION"
    actor_store.update_node_status(
        workflow_id,
        champion["node_id"],
        "COMPLETED",
        metadata_patch={"outcome": "CHAMPION", "effective_rating": champion["effective_rating"]},
    )

    # 让受保护的合规门禁和审批门禁正式挂到冠军节点之后（不可绕过）
    actor_store.splice_node(
        workflow_id,
        actor_node_id="arena_director",
        target_node_id="protected_compliance_gate",
        add_depends_on=[champion["node_id"]],
        guardrails=guardrails,
    )
    final_comp = check_ad_copy_compliance(
        champion["creative"], brand_id=brand_id, channels=cfg.channels, db_path=db_path
    )
    actor_store.update_node_status(
        workflow_id,
        "protected_compliance_gate",
        "COMPLETED" if final_comp["passed"] else "FAILED",
        metadata_patch={"passed": final_comp["passed"], "score": final_comp["score"]},
    )
    actor_store.update_node_status(workflow_id, "protected_publish_gate", "WAITING_APPROVAL")
    actor_store.update_node_status(workflow_id, "arena_director", "COMPLETED")

    evolution_result = {"evolutions": [], "verified_count": 0, "rejected_count": 0}
    if run_evolution:
        evolution_result = evolve_from_arena_run(
            db_path,
            workflow_id=workflow_id,
            brand_id=brand_id,
            champion=champion,
            eliminated=sorted(all_eliminated, key=lambda x: x["effective_rating"]),
            objections=objections,
            flagged_risk_texts=all_flagged_risks,
            auto_promote_strategy=cfg.auto_promote_strategy,
        )
        actor_store.record_event(
            workflow_id,
            "evolution_proposed",
            actor_node_id="arena_director",
            payload={
                "verified_count": evolution_result["verified_count"],
                "rejected_count": evolution_result["rejected_count"],
            },
        )

    arena_report = {
        "workflow_id": workflow_id,
        "brand_id": brand_id,
        "goal": goal,
        "execution_backend": execution_backend,
        "config": cfg.to_dict(),
        "objections_source_mode": objection_bundle["source_mode"],
        "objections_note": objection_bundle["note"],
        "objections": objections,
        "generations": generations_report,
        "champion": champion,
        "final_compliance": final_comp,
        "early_stopped": early_stopped,
        "guardrail_demo_blocked": guardrail_demo_blocked,
        "evolutions": evolution_result,
        "created_at": utc_now_ms(),
    }
    art_store.save_artifact(
        workflow_id,
        "arena_director",
        arena_report,
        artifact_type="arena_report",
        title=f"竞技场战报 · {brand_id}",
        summary=f"冠军 {champion['node_id']}（有效分 {champion['effective_rating']:.1f}，合规={'通过' if final_comp['passed'] else '未通过'}，进化候选用例 {evolution_result['verified_count']} 条）",
    )

    final_summary = (
        f"竞技场完成（backend={execution_backend}，代际={len(generations_report)}，"
        f"冠军={champion['node_id']}，有效分={champion['effective_rating']:.1f}，"
        f"合规={'PASS' if final_comp['passed'] else 'REVISE'}）。\n\n"
        f"{champion['plain_text']}"
    )
    wf_store.update_workflow_status(
        workflow_id,
        "COMPLETED" if final_comp["passed"] else "FAILED",
        final_summary,
    )
    return arena_report
