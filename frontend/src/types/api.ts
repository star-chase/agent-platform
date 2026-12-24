export type WorkflowStatus = "PLANNING" | "RUNNING" | "COMPLETED" | "FAILED" | "CANCELLED";

export type TaskStatus =
  | "PENDING"
  | "RUNNING"
  | "WAITING_APPROVAL"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED"
  | "BUDGET_EXCEEDED";

export type AgentRole =
  | "researcher"
  | "analyst"
  | "writer"
  | "market_intel"
  | "media_strategist"
  | "creative_director"
  | "ad_compliance_auditor"
  | "campaign_publisher"
  | string;

export interface DagNodeSpec {
  id: string;
  description: string;
  agent_type?: AgentRole;
  depends_on?: string[];
  requires_approval?: boolean;
  output_artifact_type?: string;
  use_blackboard?: boolean;
  revise_target?: string;
  max_revisions?: number;
  on_max_revisions?: string;
}

export interface WorkflowDag {
  nodes: DagNodeSpec[];
}

export interface WorkflowSummary {
  id: string;
  goal: string;
  status: WorkflowStatus;
  budget_usd: number | null;
  domain?: string;
  playbook_id?: string | null;
  brand_id?: string | null;
  execution_mode?: "dag" | "actor" | string;
  created_at: string;
  updated_at: string;
}

export interface WorkflowRecord extends WorkflowSummary {
  dag: WorkflowDag;
  final_output: string | null;
  metadata?: Record<string, unknown>;
}

export interface TaskRecord {
  id: string;
  workflow_id?: string | null;
  node_id: string | null;
  question: string;
  status: TaskStatus;
  answer: string | null;
  max_iterations: number;
  model?: string | null;
  provider?: string | null;
  revision_round?: number;
  started_at?: string | null;
  finished_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkflowDetailResponse {
  workflow: WorkflowRecord;
  tasks: TaskRecord[];
}

export interface StepRecord {
  id: string;
  iteration: number;
  type: "tool_call" | "final_answer" | "approval_request" | string;
  tool_name: string | null;
  tool_args: Record<string, unknown> | unknown[] | null;
  observation: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface TaskDetailResponse {
  task: TaskRecord;
  steps: StepRecord[];
}

export interface ApprovalItem {
  id: string;
  task_id: string;
  workflow_id: string | null;
  node_id: string | null;
  reason: string | null;
  created_at: string;
  question: string;
}

export interface ModelCostBreakdown {
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  cost_usd: number;
  cache_saved_usd: number;
  calls?: number;
}

export interface WorkflowCostReport {
  workflow_id: string;
  model: string;
  budget_usd: number | null;
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens?: number;
  cache_hit_rate?: number;
  cache_saved_usd?: number;
  cost_usd: number;
  planner_input_tokens?: number;
  planner_output_tokens?: number;
  planner_cost_usd?: number;
  execution_input_tokens?: number;
  execution_output_tokens?: number;
  execution_cost_usd?: number;
  compaction_input_tokens?: number;
  compaction_output_tokens?: number;
  compaction_cost_usd?: number;
  by_model?: Record<string, ModelCostBreakdown>;
}

export interface PlannerTraceSummary {
  duration_ms: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

export interface CompactionTraceSummary {
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  cost_usd: number;
}

export interface CacheTraceSummary {
  cached_input_tokens: number;
  cache_hit_rate: number;
  cache_saved_usd: number;
}

export interface TraceAttempt {
  node_id: string;
  task_id: string;
  attempt: number;
  status: TaskStatus;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  llm_ms: number;
  steps: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

export interface TraceNodeSummary {
  node_id: string;
  attempts: number;
  status: TaskStatus;
  duration_ms: number;
  llm_ms: number;
  steps: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

export interface SlowestLlmCall {
  task_id: string;
  iteration: number;
  type: string;
  tool_name: string | null;
  duration_ms: number;
  input_tokens: number;
  output_tokens: number;
}

export interface WorkflowTrace {
  workflow_id: string;
  goal: string;
  status: WorkflowStatus;
  created_at: string;
  updated_at: string;
  duration_ms: number | null;
  planner?: PlannerTraceSummary;
  compaction?: CompactionTraceSummary;
  cache?: CacheTraceSummary;
  attempts: TraceAttempt[];
  nodes: TraceNodeSummary[];
  critical_path: string[];
  critical_path_ms: number;
  slowest_node: TraceNodeSummary | null;
  most_tokens_node: TraceNodeSummary | null;
  slowest_llm_call: SlowestLlmCall | null;
  total_cost_usd: number;
}

export interface WorkflowSseEvent {
  type:
    | "workflow_state"
    | "node_state"
    | "node_dispatched"
    | "node_waiting_approval"
    | "node_revision_requested"
    | "node_finished"
    | "workflow_finished"
    | string;
  workflow_id?: string;
  goal?: string;
  status?: string;
  node_id?: string;
  task_id?: string;
  attempt?: number;
  answer?: string | null;
  // Critic–Revise 审校打回修订事件字段
  from_node?: string;
  target_node?: string;
  revision_round?: number;
  max_revisions?: number;
  issues_count?: number;
  summary?: string;
  escalated_to_approval?: boolean;
}

export type SseConnectionState = "idle" | "connecting" | "live" | "reconnecting" | "closed" | "error";

export interface MergedNodeState {
  node_id: string;
  status: TaskStatus | "UNSCHEDULED";
  attempt: number;
  revision_round?: number;
  latest_task_id: string | null;
  answer: string | null;
}

export interface RevisionEventItem {
  from_node: string;
  target_node: string;
  revision_round: number;
  max_revisions?: number;
  issues_count?: number;
  summary?: string;
  escalated_to_approval?: boolean;
  ts: string;
}

// ---- Phase 2~5 领域包、Playbook、L2 黑板、L3/L4 记忆与合规类型 ----

export interface PlaybookSummary {
  id: string;
  domain: string;
  name: string;
  description: string;
}

export interface DomainSummary {
  name: string;
  title: string;
  description: string;
  default_agent_type: string;
  default_playbook_id: string | null;
  roles: string[];
  tools: string[];
  playbooks: PlaybookSummary[];
}

export interface ArtifactRecord {
  id: string;
  workflow_id: string;
  node_id: string;
  task_id: string | null;
  artifact_type: string;
  version: number;
  title: string | null;
  summary: string | null;
  content: unknown;
  citations: string[];
  created_at: string;
}

export interface ComplianceViolation {
  severity: "high" | "medium" | "low" | string;
  location: string;
  rule: string;
  category?: string;
  matched_text: string;
  detail: string;
  suggestion: string;
}

export interface ComplianceCheckResult {
  passed: boolean;
  recommended_verdict: "PASS" | "REVISE" | "REJECT" | string;
  score: number;
  summary: string;
  checked_channels: string[];
  rules_checked: number;
  high_count: number;
  medium_count: number;
  low_count: number;
  violations: ComplianceViolation[];
}

export interface ComplianceRuleRecord {
  id: string;
  scope: string;
  rule_code: string;
  category: string;
  match_type: string;
  pattern: string;
  severity: string;
  description: string;
  suggestion: string | null;
  status: string;
}

export interface BrandSummaryItem {
  brand_id: string;
  active_memories: number;
  candidate_memories: number;
  episodic_memories: number;
}

export interface BrandMemoryRecord {
  id: string;
  brand_id: string;
  category: string;
  memory_key: string;
  value: unknown;
  status: "CANDIDATE" | "ACTIVE" | "SUPERSEDED" | "ARCHIVED" | string;
  source: string | null;
  superseded_by: string | null;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface EpisodicMemoryRecord {
  id: string;
  brand_id: string;
  memory_type: string;
  channel: string | null;
  title: string;
  summary: string;
  content: unknown;
  tags: string[];
  confidence: number;
  outcome_score: number;
  source_workflow_id: string | null;
  status: string;
  expires_at: string | null;
  created_at: string;
}

export interface MaterialUploadResult {
  material_id: string;
  filename: string;
  title: string;
  brand_id: string | null;
  char_count: number;
  line_count: number;
  parsed_json: boolean;
  brief_excerpt: string;
  artifact: ArtifactRecord | null;
  memory: BrandMemoryRecord | null;
}

export interface AuthPrincipal {
  tenant_id: string;
  role: string;
  allowed_brands: string[];
  is_wildcard: boolean;
}

export interface AuthMeResponse {
  auth_enabled: boolean;
  authenticated: boolean;
  principal: AuthPrincipal | null;
}

// ---- 动态 Actor 图、对抗进化竞技场与双轨自进化类型 ----

export interface ActorNodeRecord {
  id: string;
  workflow_id: string;
  node_id: string;
  parent_node_id: string | null;
  agent_type: string | null;
  description: string;
  depends_on: string[];
  depth: number;
  generation: number;
  status: string;
  protected: boolean;
  requires_approval: boolean;
  output_artifact_type: string | null;
  budget_quota_usd: number | null;
  metadata: Record<string, unknown>;
  created_by_actor: string | null;
  created_at: string;
  updated_at: string;
}

export interface ActorEdgeRecord {
  id: string;
  workflow_id: string;
  from_node_id: string;
  to_node_id: string;
  edge_type: "depends_on" | "spawn" | "fork" | "send" | "splice" | "cancel" | "veto" | string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface ActorEventRecord {
  id: string;
  workflow_id: string;
  seq: number;
  event_type: string;
  actor_node_id: string | null;
  target_node_id: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface ActorMessageRecord {
  id: string;
  workflow_id: string;
  from_node_id: string;
  to_node_id: string;
  msg_type: string;
  payload: Record<string, unknown>;
  read_at: string | null;
  created_at: string;
}

export interface ActorGraphSnapshot {
  workflow_id: string;
  nodes: ActorNodeRecord[];
  edges: ActorEdgeRecord[];
  events: ActorEventRecord[];
  messages: ActorMessageRecord[];
  stats: {
    total_nodes: number;
    protected_nodes: number;
    cancelled_nodes: number;
    completed_nodes: number;
    total_edges: number;
    total_messages: number;
    total_events: number;
    guardrail_blocks: number;
    max_depth: number;
    max_generation: number;
  };
}

export interface ArenaRedTeamHit {
  persona?: string;
  objection_type?: string;
  severity: string;
  matched_triggers?: string[];
  message: string;
  source_url?: string;
}

export interface ArenaContestant {
  node_id: string;
  generation: number;
  archetype: string;
  lineage: string[];
  artifact_id: string;
  plain_text: string;
  elo_rating: number;
  fatigue_score: number;
  elo_penalty: number;
  compliance_passed: boolean;
  compliance_score: number;
  compliance_penalty: number;
  red_team_hits: ArenaRedTeamHit[];
  red_team_penalty: number;
  effective_rating: number;
  wins: number;
  losses: number;
  ties: number;
  outcome: "CHAMPION" | "SURVIVOR" | "ELIMINATED" | string;
}

export interface ArenaMatch {
  id_a: string;
  id_b: string;
  forward_winner_slot: string;
  reverse_winner_slot: string;
  resolved_winner: string;
  consistent: boolean;
  position_bias_triggered: boolean;
  rationale_forward: string;
  rationale_reverse: string;
  confidence: number;
}

export interface ArenaGenerationReport {
  generation: number;
  diversity_score: number;
  contestants: ArenaContestant[];
  matches: ArenaMatch[];
  position_bias_count: number;
  position_consistency_rate: number;
}

export interface ArenaObjectionAnchor {
  persona_role: string;
  persona_label: string;
  objection_type: string;
  complaint: string;
  trigger_keywords: string[];
  source_url: string;
}

export interface ArenaReport {
  workflow_id: string;
  brand_id: string;
  goal: string;
  execution_backend: string;
  objections_source_mode: string;
  objections_note: string;
  objections: ArenaObjectionAnchor[];
  generations: ArenaGenerationReport[];
  champion: ArenaContestant;
  final_compliance: ComplianceCheckResult;
  early_stopped: boolean;
  guardrail_demo_blocked: boolean;
  evolutions: {
    verified_count: number;
    rejected_count: number;
    evolutions: MemoryEvolutionItem[];
  };
  created_at: string;
}

export interface MemoryEvolutionItem {
  id: string;
  brand_id: string | null;
  track: "strategy_card" | "compliance_rule" | string;
  target_table: string;
  target_id: string | null;
  title: string;
  diff: {
    before?: string;
    after?: string;
    rule_code?: string;
    scope?: string;
    pattern?: string;
    strategy_card?: Record<string, unknown>;
  };
  backtest: {
    gate_passed: boolean;
    reason: string;
    regex_safe?: boolean;
    new_catches?: number;
    caught_count?: number;
    bad_total?: number;
    false_positive_delta?: number;
    compliance_verified?: boolean;
    elo_margin?: number;
  };
  status: "CANDIDATE" | "VERIFIED" | "REJECTED" | "ACTIVE" | "ARCHIVED" | string;
  source_workflow_id: string | null;
  created_at: string;
}

