export const CATEGORY_COLORS: Record<string, string> = {
  coding: "#3b82f6",
  gaming: "#a855f7",
  browsing: "#eab308",
  media: "#ec4899",
  communication: "#14b8a6",
  productivity: "#22c55e",
  health: "#f97316",
  sleep: "#6366f1",
  system: "#78716c",
  other: "#64748b",
  uncategorized: "#475569",
};

export const CATEGORIES = [
  "coding",
  "gaming",
  "browsing",
  "media",
  "communication",
  "productivity",
  "health",
  "sleep",
  "system",
  "other",
];

export const SUBJECT_TYPES = [
  "app",
  "game",
  "site",
  "browser",
  "project",
  "workout",
  "contact",
  "health",
  "sleep",
  "other",
];

export function formatDuration(secs: number | null | undefined): string {
  if (secs == null || Number.isNaN(secs)) return "—";
  const mins = Math.max(0, Math.round(secs / 60));
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  if (h > 0 && m > 0) return `${h}h ${m}m`;
  if (h > 0) return `${h}h`;
  return `${m}m`;
}

export function formatHours(secs: number | null | undefined): string {
  if (secs == null || Number.isNaN(secs)) return "—";
  return `${(secs / 3600).toFixed(1)}h`;
}

export function toHourOffset(localIso: string, boundaryHour = 4): number {
  const hh = Number(localIso.slice(11, 13));
  const mm = Number(localIso.slice(14, 16));
  const ss = Number(localIso.slice(17, 19));
  let h = hh + mm / 60 + ss / 3600 - boundaryHour;
  if (h < 0) h += 24;
  return h;
}

export function formatOffsetTick(offsetHours: number, boundaryHour = 4): string {
  const total = (Math.round(offsetHours) + boundaryHour) % 24;
  return `${String(total).padStart(2, "0")}:00`;
}

export function addDays(isoDate: string, delta: number): string {
  const [y, m, d] = isoDate.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d + delta));
  return dt.toISOString().slice(0, 10);
}

export function listDaysBetween(start: string, end: string): string[] {
  const out: string[] = [];
  let cur = start;
  while (cur <= end && out.length < 180) {
    out.push(cur);
    cur = addDays(cur, 1);
  }
  return out;
}

export function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function formatClock(hours: number | null | undefined): string {
  if (hours == null || Number.isNaN(hours)) return "—";
  const minutes = ((Math.round(hours * 60) % 1440) + 1440) % 1440;
  return `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
}

export function mean(values: Array<number | null | undefined>): number | null {
  const present = values.filter((v): v is number => v != null && !Number.isNaN(v));
  return present.length ? present.reduce((a, b) => a + b, 0) / present.length : null;
}

export function stdev(values: Array<number | null | undefined>): number | null {
  const present = values.filter((v): v is number => v != null && !Number.isNaN(v));
  if (present.length < 2) return null;
  const m = present.reduce((a, b) => a + b, 0) / present.length;
  return Math.sqrt(present.reduce((a, v) => a + (v - m) ** 2, 0) / (present.length - 1));
}

export function goTo(hash: string): void {
  window.location.hash = hash;
}
