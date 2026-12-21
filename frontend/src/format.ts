export const CATEGORY_COLORS: Record<string, string> = {
  coding: "#3b82f6",
  gaming: "#a855f7",
  browsing: "#eab308",
  media: "#ec4899",
  communication: "#14b8a6",
  productivity: "#22c55e",
  health: "#f97316",
  sleep: "#6366f1",
  offline: "#84cc16",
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
  "place",
  "offline",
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
  "activity",
  "contact",
  "health",
  "sleep",
  "place",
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

export function formatHour(hour: number): string {
  const h = ((hour % 24) + 24) % 24;
  return `${h % 12 || 12} ${h < 12 ? "AM" : "PM"}`;
}

export function formatClock(localIso: string): string {
  const h = Number(localIso.slice(11, 13));
  return `${h % 12 || 12}:${localIso.slice(14, 16)} ${h < 12 ? "AM" : "PM"}`;
}

export function formatOffsetTick(offsetHours: number, boundaryHour = 4): string {
  return formatHour(Math.round(offsetHours) + boundaryHour);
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

function inlineMarkdown(text: string): string {
  return escapeHtml(text)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
}

export function renderMarkdown(text: string): string {
  const out: string[] = [];
  const lists: Array<{ kind: "ul" | "ol"; indent: number }> = [];
  let para: string[] = [];
  const flushPara = () => {
    if (para.length) out.push(`<p>${para.map(inlineMarkdown).join("<br>")}</p>`);
    para = [];
  };
  const closeList = () => {
    while (lists.length) out.push(`</li></${lists.pop()!.kind}>`);
  };
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const indent = raw.length - raw.trimStart().length;
    const item = line.match(/^(?:([*+-])|\d+[.)])\s+(.*)$/);
    const heading = line.match(/^#{1,6}\s+(.*)$/);
    if (item) {
      flushPara();
      const kind = item[1] ? "ul" : "ol";
      while (lists.length && lists[lists.length - 1].indent > indent) out.push(`</li></${lists.pop()!.kind}>`);
      const top = lists[lists.length - 1];
      if (top && top.indent === indent && top.kind !== kind) out.push(`</li></${lists.pop()!.kind}>`);
      const current = lists[lists.length - 1];
      if (current && current.indent === indent) {
        out.push("</li>");
      } else {
        out.push(`<${kind}>`);
        lists.push({ kind, indent });
      }
      out.push(`<li>${inlineMarkdown(item[2])}`);
    } else if (heading) {
      flushPara();
      closeList();
      out.push(`<h4>${inlineMarkdown(heading[1])}</h4>`);
    } else if (!line) {
      flushPara();
      closeList();
    } else {
      closeList();
      para.push(line);
    }
  }
  flushPara();
  closeList();
  return out.join("");
}

export function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function parts(isoDate: string): { y: number; m: number; d: number; wd: number } {
  const [y, m, d] = isoDate.split("-").map(Number);
  return { y, m, d, wd: new Date(Date.UTC(y, m - 1, d)).getUTCDay() };
}

export function formatDayLabel(isoDate: string): string {
  const { m, d, wd } = parts(isoDate);
  return `${WEEKDAYS[wd]}, ${MONTHS[m - 1]} ${d}`;
}

export function formatRangeLabel(start: string, end: string, currentYear: number): string {
  const a = parts(start);
  const b = parts(end);
  const year = (y: number) => (y === currentYear ? "" : `, ${y}`);
  if (start === end) return `${formatDayLabel(start)}${year(a.y)}`;
  if (a.y !== b.y) return `${MONTHS[a.m - 1]} ${a.d}, ${a.y} – ${MONTHS[b.m - 1]} ${b.d}, ${b.y}`;
  if (a.m === b.m) return `${MONTHS[a.m - 1]} ${a.d} – ${b.d}${year(b.y)}`;
  return `${MONTHS[a.m - 1]} ${a.d} – ${MONTHS[b.m - 1]} ${b.d}${year(b.y)}`;
}
