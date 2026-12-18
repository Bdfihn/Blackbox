import type { AskStreamEvent, DashboardResponse, HealthInfo, SegmentDetail, SegmentRow } from "./types";

export async function fetchHealth(): Promise<HealthInfo> {
  const res = await fetch("/api/health");
  if (!res.ok) throw new Error(`Health check failed: ${res.status}`);
  return res.json();
}

export async function fetchDashboard(params: {
  start: string;
  end: string;
  category?: string;
  entity_id?: number | null;
}): Promise<DashboardResponse> {
  const qs = new URLSearchParams({ start: params.start, end: params.end });
  if (params.category) qs.set("category", params.category);
  if (params.entity_id != null) qs.set("entity_id", String(params.entity_id));
  const res = await fetch(`/api/dashboard?${qs.toString()}`);
  if (!res.ok) throw new Error(`Dashboard request failed: ${res.status}`);
  return res.json();
}

export async function fetchSegmentDetail(id: number): Promise<SegmentDetail> {
  const res = await fetch(`/api/segments/${id}`);
  if (!res.ok) throw new Error(`Failed to fetch segment ${id}`);
  return res.json();
}

export async function updateSegmentLabel(id: number, label: string): Promise<SegmentRow> {
  const res = await fetch(`/api/segments/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ label }),
  });
  if (!res.ok) throw new Error(`Failed to update segment ${id}`);
  return res.json();
}

export async function updateEntity(
  id: number,
  patch: { name?: string; type?: string; category?: string }
): Promise<void> {
  const res = await fetch(`/api/entities/${id}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Failed to update entity ${id}`);
}

export async function reassignAlias(
  identifier: string,
  payload: { entity_id?: number; name?: string; type?: string; category?: string }
): Promise<void> {
  const res = await fetch(`/api/aliases/${encodeURIComponent(identifier)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to reassign alias ${identifier}`);
}

export async function* streamAskQuestion(question: string): AsyncGenerator<AskStreamEvent> {
  const res = await fetch("/api/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
  });
  if (!res.ok) {
    throw new Error(`Ask failed: ${res.status}`);
  }
  const reader = res.body?.getReader();
  if (!reader) return;

  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() ?? "";
    for (const part of parts) {
      for (const line of part.split("\n")) {
        if (line.startsWith("data: ")) {
          const raw = line.slice(6).trim();
          if (!raw) continue;
          yield JSON.parse(raw) as AskStreamEvent;
        }
      }
    }
  }
}
