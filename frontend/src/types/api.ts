export type WorkflowStatus = "PLANNING" | "RUNNING" | "COMPLETED" | "FAILED";

export type TaskStatus =
  | "PENDING"
  | "RUNNING"
  | "WAITING_APPROVAL"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED"
  | "BUDGET_EXCEEDED";

export type AgentRole = "researcher" | "analyst" | "writer" | string;

export interface DagNodeSpec {
  id: string;
  description: string;
  agent_type?: AgentRole;
  depends_on?: string[];
  requires_approval?: boolean;
}

export interface WorkflowDag {
  nodes: DagNodeSpec[];
}

export interface WorkflowSummary {
  id: string;
  goal: string;
  status: WorkflowStatus;
  budget_usd: number | null;
  created_at: string;
  updated_at: string;
}

export interface WorkflowRecord extends WorkflowSummary {
  dag: WorkflowDag;
  final_output: string | null;
}

export interface TaskRecord {
  id: string;
  workflow_id?: string | null;
  node_id: string | null;
  question: string;
  status: TaskStatus;
  answer: string | null;
  max_iterations: number;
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
}

export type SseConnectionState = "idle" | "connecting" | "live" | "reconnecting" | "closed" | "error";

export interface MergedNodeState {
  node_id: string;
  status: TaskStatus | "UNSCHEDULED";
  attempt: number;
  latest_task_id: string | null;
  answer: string | null;
}
