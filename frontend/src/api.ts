import type {
  ActivityDetail,
  ActivityRow,
  AskStreamEvent,
  DashboardResponse,
  HealthInfo,
  SubjectDetail,
  SubjectSummary,
  SummaryStreamEvent,
} from "./types";

export async function fetchHealth(): Promise<HealthInfo> {
  const res = await fetch("/api/health");
  if (!res.ok) throw new Error(`Health check failed: ${res.status}`);
  return res.json();
}

export async function fetchDashboard(params: {
  start: string;
  end: string;
  category?: string;
}): Promise<DashboardResponse> {
  const qs = new URLSearchParams({ start: params.start, end: params.end });
  if (params.category) qs.set("category", params.category);
  const res = await fetch(`/api/dashboard?${qs.toString()}`);
  if (!res.ok) throw new Error(`Dashboard request failed: ${res.status}`);
  return res.json();
}

export async function fetchActivityDetail(id: number): Promise<ActivityDetail> {
  const res = await fetch(`/api/activities/${id}`);
  if (!res.ok) throw new Error(`Failed to fetch activity ${id}`);
  return res.json();
}

export async function updateActivityTitle(id: number, title: string): Promise<ActivityRow> {
  const res = await fetch(`/api/activities/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
  if (!res.ok) throw new Error(`Failed to update activity ${id}`);
  return res.json();
}

export async function updateSubject(
  id: number,
  patch: { name?: string; type?: string; category?: string }
): Promise<void> {
  const res = await fetch(`/api/subjects/${id}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Failed to update subject ${id}`);
}

export async function reassignAlias(
  identifier: string,
  payload: { subject_id?: number; name?: string; type?: string; category?: string }
): Promise<void> {
  const res = await fetch(`/api/aliases/${encodeURIComponent(identifier)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to reassign alias ${identifier}`);
}

async function* readEventStream<T>(res: Response): AsyncGenerator<T> {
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
        if (!line.startsWith("data: ")) continue;
        const raw = line.slice(6).trim();
        if (raw) yield JSON.parse(raw) as T;
      }
    }
  }
}

async function postStream(path: string, body: unknown): Promise<Response> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${path} failed: ${res.status}`);
  return res;
}

export async function* streamAskQuestion(question: string): AsyncGenerator<AskStreamEvent> {
  yield* readEventStream<AskStreamEvent>(await postStream("/api/ask", { question }));
}

export async function* streamSummary(start: string, end: string): AsyncGenerator<SummaryStreamEvent> {
  yield* readEventStream<SummaryStreamEvent>(await postStream("/api/summary", { start, end }));
}

export async function fetchSubjects(): Promise<SubjectSummary[]> {
  const res = await fetch("/api/subjects");
  if (!res.ok) throw new Error(`Failed to fetch subjects: ${res.status}`);
  return (await res.json()).subjects;
}

export async function fetchSubjectDetail(id: number, start: string, end: string): Promise<SubjectDetail> {
  const qs = new URLSearchParams({ start, end });
  const res = await fetch(`/api/subjects/${id}/detail?${qs.toString()}`);
  if (!res.ok) throw new Error(`Failed to fetch subject ${id}: ${res.status}`);
  return res.json();
}

export async function mergeSubject(id: number, into: number): Promise<void> {
  const res = await fetch(`/api/subjects/${id}/merge`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ into }),
  });
  if (!res.ok) throw new Error(`Failed to merge subject ${id}: ${res.status}`);
}
