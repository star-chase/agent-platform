import type {
  ApprovalItem,
  SseConnectionState,
  TaskDetailResponse,
  WorkflowCostReport,
  WorkflowDetailResponse,
  WorkflowSseEvent,
  WorkflowSummary,
  WorkflowTrace,
} from "../types/api";

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    ...init,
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

export async function listWorkflows(limit = 30): Promise<WorkflowSummary[]> {
  const data = await requestJson<{ workflows: WorkflowSummary[] }>(`/workflows?limit=${limit}`);
  return data.workflows;
}

export async function submitWorkflow(goal: string, budgetUsd: number | null): Promise<{
  workflow_id: string;
  status: string;
}> {
  return requestJson("/workflows", {
    method: "POST",
    body: JSON.stringify({
      goal,
      budget_usd: budgetUsd,
    }),
  });
}

export async function getWorkflowDetail(workflowId: string): Promise<WorkflowDetailResponse> {
  return requestJson<WorkflowDetailResponse>(`/workflows/${encodeURIComponent(workflowId)}`);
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

export interface SseSubscriptionOptions {
  workflowId: string;
  onEvent: (event: WorkflowSseEvent) => void;
  onStateChange: (state: SseConnectionState) => void;
  maxRetries?: number;
}

/**
 * 健壮的 Workflow SSE 订阅：
 * - 后端采用「先订阅 Redis、再吐全量 DB 快照、再推增量事件」防丢机制；
 * - 前端配合指数退避自动重连（1s -> 2s -> 4s -> 8s）与主动清理，终态自动关闭不再重连。
 */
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

  const connect = () => {
    if (disposed || terminalReached) return;
    closeSource();
    onStateChange(attempt === 0 ? "connecting" : "reconnecting");

    const es = new EventSource(`/workflows/${encodeURIComponent(workflowId)}/events`);
    source = es;

    es.onopen = () => {
      if (disposed) return;
      attempt = 0;
      onStateChange("live");
    };

    es.onmessage = (msg) => {
      if (disposed || !msg.data) return;
      try {
        const parsed = JSON.parse(msg.data) as WorkflowSseEvent;
        onEvent(parsed);
        if (
          parsed.type === "workflow_finished" ||
          (parsed.type === "workflow_state" &&
            (parsed.status === "COMPLETED" || parsed.status === "FAILED"))
        ) {
          terminalReached = true;
          closeSource();
          onStateChange("closed");
        }
      } catch {
        // ignore non-json heartbeat frames
      }
    };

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
