import type { AskStreamEvent, DashboardResponse, Gap, GapDraftResult, GapSegment, HealthInfo, ActivityDetail, ActivityRow, SettingsInfo, SubjectDetail, SubjectSummary } from "./types";

export async function fetchHealth(): Promise<HealthInfo> {
  const res = await fetch("/api/health");
  if (!res.ok) throw new Error(`Health check failed: ${res.status}`);
  return res.json();
}

export async function fetchDashboard(params: {
  start: string;
  end: string;
  category?: string;
  subjectCategory?: string;
}): Promise<DashboardResponse> {
  const qs = new URLSearchParams({ start: params.start, end: params.end });
  if (params.category) qs.set("category", params.category);
  if (params.subjectCategory) qs.set("subject_category", params.subjectCategory);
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

export async function reopenAnswer(id: number, keepText: boolean): Promise<void> {
  const res = await fetch(`/api/activities/${id}/reopen`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ keep_text: keepText }),
  });
  if (!res.ok) throw new Error(`Failed to reopen activity ${id}`);
  window.dispatchEvent(new Event("gaps-changed"));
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

export interface AskTurn {
  question: string;
  answer: string;
  queries: string[];
}

export async function* streamAskQuestion(question: string, history: AskTurn[]): AsyncGenerator<AskStreamEvent> {
  const res = await fetch("/api/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, history }),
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

export async function fetchSuggestions(): Promise<string[]> {
  const res = await fetch("/api/suggestions");
  if (!res.ok) throw new Error(`Suggestions failed: ${res.status}`);
  return (await res.json()).questions;
}

export async function fetchSubjectDetail(id: number, start: string, end: string): Promise<SubjectDetail> {
  const res = await fetch(`/api/subjects/${id}?${new URLSearchParams({ start, end })}`);
  if (!res.ok) throw new Error(`Failed to fetch subject ${id}`);
  return res.json();
}

export async function fetchSubjects(): Promise<SubjectSummary[]> {
  const res = await fetch("/api/subjects");
  if (!res.ok) throw new Error("Failed to fetch subjects");
  return (await res.json()).subjects;
}

export async function fetchSettings(): Promise<SettingsInfo> {
  const res = await fetch("/api/settings");
  if (!res.ok) throw new Error("Failed to load settings");
  return res.json();
}

export async function saveSettings(patch: { day_boundary_hour?: number; models?: Record<string, string> }): Promise<void> {
  const res = await fetch("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error((await res.json()).detail ?? "Failed to save settings");
}

export async function fetchGaps(): Promise<Gap[]> {
  const res = await fetch("/api/gaps");
  if (!res.ok) throw new Error("Failed to load gaps");
  return (await res.json()).gaps;
}

export async function draftGap(gap: Gap, text: string): Promise<GapDraftResult> {
  const res = await fetch("/api/gaps/draft", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ start: gap.start, end: gap.end, text }),
  });
  if (!res.ok) throw new Error((await res.json()).detail ?? "Failed to draft");
  return res.json();
}

export async function answerGap(gap: Gap, text: string, segments: GapSegment[]): Promise<void> {
  const res = await fetch("/api/gaps", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ start: gap.start, end: gap.end, text, segments }),
  });
  if (!res.ok) throw new Error((await res.json()).detail ?? "Failed to save");
}
