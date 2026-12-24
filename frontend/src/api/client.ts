import type {
  ActorGraphSnapshot,
  ApprovalItem,
  ArenaReport,
  ArtifactRecord,
  AuthMeResponse,
  BrandMemoryRecord,
  BrandSummaryItem,
  ComplianceCheckResult,
  ComplianceRuleRecord,
  DomainSummary,
  EpisodicMemoryRecord,
  MaterialUploadResult,
  MemoryEvolutionItem,
  PlaybookSummary,
  SseConnectionState,
  TaskDetailResponse,
  WorkflowCostReport,
  WorkflowDetailResponse,
  WorkflowSseEvent,
  WorkflowSummary,
  WorkflowTrace,
} from "../types/api";

const API_KEY_STORAGE = "agent_platform_api_key";

export function getStoredApiKey(): string {
  try {
    return window.sessionStorage.getItem(API_KEY_STORAGE) ?? "";
  } catch {
    return "";
  }
}

export function setStoredApiKey(key: string): void {
  try {
    const trimmed = key.trim();
    if (trimmed) {
      window.sessionStorage.setItem(API_KEY_STORAGE, trimmed);
    } else {
      window.sessionStorage.removeItem(API_KEY_STORAGE);
    }
  } catch {
    // ignore storage restriction
  }
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const apiKey = getStoredApiKey();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(apiKey ? { "X-API-Key": apiKey } : {}),
    ...((init?.headers as Record<string, string> | undefined) ?? {}),
  };
  const resp = await fetch(url, {
    ...init,
    headers,
  });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const body = (await resp.json()) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // ignore non-json error body
    }
    throw new Error(detail);
  }
  return (await resp.json()) as T;
}

export async function checkHealth(): Promise<boolean> {
  try {
    const res = await requestJson<{ status: string }>("/health");
    return res.status === "ok";
  } catch {
    return false;
  }
}

export async function getAuthMe(): Promise<AuthMeResponse> {
  return requestJson<AuthMeResponse>("/auth/me");
}

export async function listDomains(): Promise<DomainSummary[]> {
  const data = await requestJson<{ domains: DomainSummary[] }>("/domains");
  return data.domains;
}

export async function listPlaybooks(domain?: string): Promise<PlaybookSummary[]> {
  const qs = domain ? `?domain=${encodeURIComponent(domain)}` : "";
  const data = await requestJson<{ playbooks: PlaybookSummary[] }>(`/playbooks${qs}`);
  return data.playbooks;
}

export async function listWorkflows(limit = 30, domain?: string): Promise<WorkflowSummary[]> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (domain && domain !== "all") {
    params.set("domain", domain);
  }
  const data = await requestJson<{ workflows: WorkflowSummary[] }>(`/workflows?${params.toString()}`);
  return data.workflows;
}

export interface SubmitWorkflowPayload {
  goal: string;
  budget_usd: number | null;
  domain?: string;
  playbook_id?: string | null;
  context?: Record<string, unknown> | null;
}

export async function submitWorkflow(payload: SubmitWorkflowPayload): Promise<{
  workflow_id: string;
  status: string;
  domain?: string;
  playbook_id?: string | null;
}> {
  return requestJson("/workflows", {
    method: "POST",
    body: JSON.stringify({
      goal: payload.goal,
      budget_usd: payload.budget_usd,
      domain: payload.domain ?? "general",
      playbook_id: payload.playbook_id ?? null,
      context: payload.context ?? null,
    }),
  });
}

export async function getWorkflowDetail(workflowId: string): Promise<WorkflowDetailResponse> {
  return requestJson<WorkflowDetailResponse>(`/workflows/${encodeURIComponent(workflowId)}`);
}

export async function getWorkflowArtifacts(workflowId: string): Promise<ArtifactRecord[]> {
  const data = await requestJson<{ workflow_id: string; artifacts: ArtifactRecord[] }>(
    `/workflows/${encodeURIComponent(workflowId)}/artifacts`
  );
  return data.artifacts;
}

export async function getWorkflowCost(workflowId: string): Promise<WorkflowCostReport> {
  return requestJson<WorkflowCostReport>(`/workflows/${encodeURIComponent(workflowId)}/cost`);
}

export async function getWorkflowTrace(workflowId: string): Promise<WorkflowTrace> {
  return requestJson<WorkflowTrace>(`/workflows/${encodeURIComponent(workflowId)}/trace`);
}

export async function getTaskDetail(taskId: string): Promise<TaskDetailResponse> {
  return requestJson<TaskDetailResponse>(`/tasks/${encodeURIComponent(taskId)}`);
}

export async function cancelTask(taskId: string): Promise<{ task_id: string; status: string }> {
  return requestJson(`/tasks/${encodeURIComponent(taskId)}/cancel`, { method: "POST" });
}

export async function listPendingApprovals(): Promise<ApprovalItem[]> {
  const data = await requestJson<{ approvals: ApprovalItem[] }>("/approvals/pending");
  return data.approvals;
}

export async function decideApproval(
  approvalId: string,
  approved: boolean,
  comment: string,
  decidedBy = "workbench-operator"
): Promise<{ task_id: string; task_status: string; should_enqueue: boolean }> {
  return requestJson(`/approvals/${encodeURIComponent(approvalId)}/decide`, {
    method: "POST",
    body: JSON.stringify({
      approved,
      comment: comment.trim() || null,
      decided_by: decidedBy,
    }),
  });
}

// ---- 品牌记忆（L3/L4）、合规检查与素材上传 API ----

export async function listBrands(): Promise<BrandSummaryItem[]> {
  const data = await requestJson<{ brands: BrandSummaryItem[] }>("/brands");
  return data.brands;
}

export async function seedDemoBrandLumi(): Promise<{ brand_id: string; seeded_items: number }> {
  return requestJson("/brands/demo-seed", { method: "POST" });
}

export async function listBrandMemories(
  brandId: string,
  status: string = "ALL"
): Promise<BrandMemoryRecord[]> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  const data = await requestJson<{ brand_id: string; memories: BrandMemoryRecord[] }>(
    `/brands/${encodeURIComponent(brandId)}/memories${qs}`
  );
  return data.memories;
}

export async function putBrandMemory(
  brandId: string,
  payload: {
    category: string;
    memory_key: string;
    value: unknown;
    status?: string;
    source?: string;
  }
): Promise<BrandMemoryRecord> {
  const data = await requestJson<{ memory: BrandMemoryRecord }>(
    `/brands/${encodeURIComponent(brandId)}/memories`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
  return data.memory;
}

export async function listBrandEpisodic(
  brandId: string,
  query = "",
  limit = 15
): Promise<EpisodicMemoryRecord[]> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (query.trim()) params.set("query", query.trim());
  const data = await requestJson<{ brand_id: string; memories: EpisodicMemoryRecord[] }>(
    `/brands/${encodeURIComponent(brandId)}/episodic?${params.toString()}`
  );
  return data.memories;
}

export async function promoteMemory(
  table: "brand_memories" | "episodic_memories" | "compliance_rules",
  memoryId: string
): Promise<unknown> {
  return requestJson(
    `/memories/${encodeURIComponent(table)}/${encodeURIComponent(memoryId)}/promote`,
    { method: "POST" }
  );
}

export async function archiveMemory(
  table: "brand_memories" | "episodic_memories" | "compliance_rules",
  memoryId: string
): Promise<unknown> {
  return requestJson(
    `/memories/${encodeURIComponent(table)}/${encodeURIComponent(memoryId)}/archive`,
    { method: "POST" }
  );
}

export async function listComplianceRules(
  brandId?: string,
  channel?: string
): Promise<ComplianceRuleRecord[]> {
  const params = new URLSearchParams();
  if (brandId) params.set("brand_id", brandId);
  if (channel) params.set("channel", channel);
  const qs = params.toString() ? `?${params.toString()}` : "";
  const data = await requestJson<{ rules: ComplianceRuleRecord[] }>(`/compliance/rules${qs}`);
  return data.rules;
}

export async function checkAdCompliance(payload: {
  content: string | Record<string, unknown>;
  brand_id?: string | null;
  channels?: string[] | null;
}): Promise<ComplianceCheckResult> {
  return requestJson<ComplianceCheckResult>("/compliance/check", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function uploadMaterial(payload: {
  filename: string;
  content: string;
  title?: string;
  brand_id?: string | null;
  workflow_id?: string | null;
  save_as_memory_category?: string | null;
}): Promise<MaterialUploadResult> {
  return requestJson<MaterialUploadResult>("/materials/upload", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface SseSubscriptionOptions {
  workflowId: string;
  onEvent: (event: WorkflowSseEvent) => void;
  onStateChange: (state: SseConnectionState) => void;
  maxRetries?: number;
}

export const WORKFLOW_SSE_EVENT_TYPES = [
  "workflow_state",
  "node_state",
  "node_dispatched",
  "node_waiting_approval",
  "node_revision_requested",
  "node_finished",
  "workflow_finished",
] as const;

export function subscribeWorkflowEvents({
  workflowId,
  onEvent,
  onStateChange,
  maxRetries = 6,
}: SseSubscriptionOptions): () => void {
  let disposed = false;
  let source: EventSource | null = null;
  let retryTimer: number | null = null;
  let attempt = 0;
  let terminalReached = false;

  const clearTimer = () => {
    if (retryTimer !== null) {
      window.clearTimeout(retryTimer);
      retryTimer = null;
    }
  };

  const closeSource = () => {
    if (source) {
      source.close();
      source = null;
    }
  };

  const handleMessage = (msg: MessageEvent<string>) => {
    if (disposed || !msg.data) return;
    try {
      const parsed = JSON.parse(msg.data) as WorkflowSseEvent;
      const event: WorkflowSseEvent = parsed.type
        ? parsed
        : { ...parsed, type: msg.type || "message" };
      onEvent(event);
      if (
        event.type === "workflow_finished" ||
        (event.type === "workflow_state" &&
          (event.status === "COMPLETED" || event.status === "FAILED" || event.status === "CANCELLED"))
      ) {
        terminalReached = true;
        closeSource();
        onStateChange("closed");
      }
    } catch {
      // ignore non-json heartbeat frames
    }
  };

  const connect = () => {
    if (disposed || terminalReached) return;
    closeSource();
    onStateChange(attempt === 0 ? "connecting" : "reconnecting");

    const apiKey = getStoredApiKey();
    const qs = apiKey ? `?api_key=${encodeURIComponent(apiKey)}` : "";
    const es = new EventSource(`/workflows/${encodeURIComponent(workflowId)}/events${qs}`);
    source = es;

    es.onopen = () => {
      if (disposed) return;
      attempt = 0;
      onStateChange("live");
    };

    es.onmessage = handleMessage;
    for (const eventType of WORKFLOW_SSE_EVENT_TYPES) {
      es.addEventListener(eventType, handleMessage as EventListener);
    }

    es.onerror = () => {
      closeSource();
      if (disposed || terminalReached) return;
      attempt += 1;
      if (attempt > maxRetries) {
        onStateChange("error");
        return;
      }
      onStateChange("reconnecting");
      const delayMs = Math.min(8000, 1000 * 2 ** (attempt - 1));
      clearTimer();
      retryTimer = window.setTimeout(connect, delayMs);
    };
  };

  connect();

  return () => {
    disposed = true;
    clearTimer();
    closeSource();
  };
}

// ---- 动态 Actor 图、对抗进化竞技场与双轨自进化 API ----

export async function seedAllDemoBrands(): Promise<{
  brands: { brand_id: string; seeded_items: number }[];
}> {
  return requestJson("/brands/demo-seed-all", { method: "POST" });
}

export async function runArenaWorkflow(payload: {
  goal: string;
  brand_id: string;
  channels?: string[];
  generations?: number;
  population_size?: number;
  budget_usd?: number | null;
  mode?: "auto" | "deterministic_arena_sim" | "live" | "replay";
}): Promise<ArenaReport> {
  return requestJson<ArenaReport>("/arena/run", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getActorGraph(workflowId: string): Promise<ActorGraphSnapshot> {
  return requestJson<ActorGraphSnapshot>(
    `/workflows/${encodeURIComponent(workflowId)}/actor-graph`
  );
}

export async function getArenaReport(
  workflowId: string
): Promise<{ workflow_id: string; arena_report: ArenaReport | null; artifact_id?: string }> {
  return requestJson(`/workflows/${encodeURIComponent(workflowId)}/arena`);
}

export async function listEvolutions(params?: {
  brand_id?: string;
  track?: string;
  status?: string;
}): Promise<MemoryEvolutionItem[]> {
  const qs = new URLSearchParams();
  if (params?.brand_id) qs.set("brand_id", params.brand_id);
  if (params?.track) qs.set("track", params.track);
  if (params?.status) qs.set("status", params.status);
  const query = qs.toString() ? `?${qs.toString()}` : "";
  const data = await requestJson<{ evolutions: MemoryEvolutionItem[] }>(`/evolutions${query}`);
  return data.evolutions;
}

export async function promoteEvolution(evolutionId: string): Promise<MemoryEvolutionItem> {
  const data = await requestJson<{ evolution: MemoryEvolutionItem }>(
    `/evolutions/${encodeURIComponent(evolutionId)}/promote`,
    { method: "POST" }
  );
  return data.evolution;
}

export async function archiveEvolution(evolutionId: string): Promise<{ archived: boolean }> {
  return requestJson(`/evolutions/${encodeURIComponent(evolutionId)}/archive`, {
    method: "POST",
  });
}

