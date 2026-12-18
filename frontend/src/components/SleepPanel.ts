import * as Plot from "@observablehq/plot";
import { formatDayLabel, formatDuration } from "../format";
import type { DayRow, SleepStageRow } from "../types";

const STAGES = ["Awake", "REM", "Core", "Deep"] as const;
type Stage = (typeof STAGES)[number];

const STAGE_COLORS: Record<Stage, string> = {
  Awake: "#f0714e",
  REM: "#93c5fd",
  Core: "#3b82f6",
  Deep: "#4338ca",
};

const STAGE_OF: Record<string, Stage> = {
  awake: "Awake",
  rem: "REM",
  core: "Core",
  asleep: "Core",
  deep: "Deep",
};

interface Segment {
  night: string;
  stage: Stage;
  level: number;
  x1: number;
  x2: number;
  startLocal: string;
  endLocal: string;
  secs: number;
}

function hoursSinceNoon(night: string, local: string): number {
  const dayOffset = (Date.parse(local.slice(0, 10)) - Date.parse(night)) / 86_400_000;
  const [hh, mm, ss] = local.slice(11, 19).split(":").map(Number);
  return dayOffset * 24 + hh + mm / 60 + ss / 3600 - 12;
}

function clockTick(x: number): string {
  const h = (((Math.round(x) + 12) % 24) + 24) % 24;
  return `${String(h).padStart(2, "0")}:00`;
}

function toSegments(rows: SleepStageRow[]): Segment[] {
  return rows.map((r) => {
    const stage = STAGE_OF[r.stage] ?? "Core";
    return {
      night: r.logical_day,
      stage,
      level: STAGES.length - 1 - STAGES.indexOf(stage),
      x1: hoursSinceNoon(r.logical_day, r.start_local),
      x2: hoursSinceNoon(r.logical_day, r.end_local),
      startLocal: r.start_local.slice(11, 16),
      endLocal: r.end_local.slice(11, 16),
      secs: r.duration_secs,
    };
  });
}

function stageLegend(segments: Segment[], nights: number): HTMLElement {
  const totals = new Map<Stage, number>(STAGES.map((s) => [s, 0]));
  for (const s of segments) totals.set(s.stage, (totals.get(s.stage) ?? 0) + s.secs);
  const all = [...totals.values()].reduce((a, b) => a + b, 0) || 1;
  const el = document.createElement("div");
  el.className = "stage-legend";
  el.innerHTML = STAGES.map((stage) => {
    const secs = (totals.get(stage) ?? 0) / nights;
    return `
      <div class="stage-legend-row">
        <span class="legend-dot" style="background:${STAGE_COLORS[stage]}"></span>
        <span class="stage-name">${stage}</span>
        <span class="stage-value">${formatDuration(secs)}</span>
        <span class="stage-pct">${Math.round((100 * (totals.get(stage) ?? 0)) / all)}%</span>
      </div>`;
  }).join("");
  return el;
}

function xDomain(segments: Segment[]): [number, number] {
  const lo = Math.floor(Math.min(...segments.map((s) => s.x1)));
  const hi = Math.ceil(Math.max(...segments.map((s) => s.x2)));
  return [lo, hi];
}

function stageTip(s: Segment): string {
  return `${s.stage}\n${s.startLocal}–${s.endLocal} · ${formatDuration(s.secs)}`;
}

function hypnogram(segments: Segment[], width: number): Element {
  const ordered = [...segments].sort((a, b) => a.x1 - b.x1);
  const transitions = ordered.slice(1).map((s, i) => ({ x: s.x1, y1: ordered[i].level, y2: s.level }));
  return Plot.plot({
    width,
    height: 200,
    marginLeft: 56,
    marginBottom: 30,
    x: { domain: xDomain(segments), tickFormat: clockTick, ticks: 8, label: null },
    y: {
      domain: [-0.5, STAGES.length - 0.5],
      ticks: STAGES.map((_, i) => i),
      tickFormat: (i: number) => STAGES[STAGES.length - 1 - i],
      label: null,
      tickSize: 0,
    },
    marks: [
      Plot.ruleX(transitions, { x: "x", y1: "y1", y2: "y2", stroke: "#3a4150", strokeWidth: 1 }),
      Plot.rectY(ordered, {
        x1: "x1",
        x2: "x2",
        y1: (d: Segment) => d.level - 0.32,
        y2: (d: Segment) => d.level + 0.32,
        fill: (d: Segment) => STAGE_COLORS[d.stage],
        rx: 3,
        title: stageTip,
      }),
    ],
  });
}

function clockHours(local: string): number {
  const [hh, mm] = local.slice(11, 16).split(":").map(Number);
  return hh + mm / 60;
}

function clockLabel(hours: number): string {
  const mins = Math.round((((hours % 24) + 24) % 24) * 60) % 1440;
  return `${String(Math.floor(mins / 60)).padStart(2, "0")}:${String(mins % 60).padStart(2, "0")}`;
}

function averageBedAndWake(rows: SleepStageRow[]): { bed: number; wake: number } | null {
  const sessions: Array<{ start: string; end: string; secs: number; night: string }> = [];
  for (const r of rows) {
    if (r.stage === "awake") continue;
    const last = sessions[sessions.length - 1];
    if (last && Date.parse(r.start_local) - Date.parse(last.end) <= 3 * 3600_000) {
      if (r.end_local > last.end) last.end = r.end_local;
      last.secs += r.duration_secs;
    } else {
      sessions.push({ start: r.start_local, end: r.end_local, secs: r.duration_secs, night: r.logical_day });
    }
  }
  const first = sessions[0];
  if (first && first.start.slice(0, 10) === first.night && clockHours(first.start) < 12) sessions.shift();
  const main = sessions.filter((s) => s.secs >= 3 * 3600);
  if (main.length < 2) return null;
  const median = (vals: number[]) => {
    const sorted = [...vals].sort((a, b) => a - b);
    const mid = Math.floor(sorted.length / 2);
    return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
  };
  return {
    bed: median(main.map((s) => clockHours(s.start)).map((h) => (h < 12 ? h + 24 : h))),
    wake: median(main.map((s) => clockHours(s.end)).map((h) => (h >= 18 ? h - 24 : h))),
  };
}

function nightRows(segments: Segment[], nights: string[], width: number, rows: SleepStageRow[]): Element {
  const avg = averageBedAndWake(rows);
  const lines = avg
    ? [
        { x: avg.bed - 12, label: `bed ${clockLabel(avg.bed)}` },
        { x: avg.wake + 12, label: `wake ${clockLabel(avg.wake)}` },
      ]
    : [];
  const [lo, hi] = xDomain(segments);
  const domain: [number, number] = [
    Math.min(lo, ...lines.map((l) => Math.floor(l.x))),
    Math.max(hi, ...lines.map((l) => Math.ceil(l.x))),
  ];
  return Plot.plot({
    width,
    height: Math.max(120, nights.length * 26 + 56),
    marginLeft: 84,
    marginTop: 22,
    marginBottom: 30,
    x: { domain, tickFormat: clockTick, ticks: 10, label: null, grid: true },
    y: { domain: nights, label: null, tickSize: 0, padding: 0.3, tickFormat: formatDayLabel },
    marks: [
      Plot.barX(segments, {
        x1: "x1",
        x2: "x2",
        y: "night",
        fill: (d: Segment) => STAGE_COLORS[d.stage],
        title: stageTip,
      }),
      Plot.ruleX(lines, { x: "x", stroke: "#cbd5e1", strokeWidth: 1, strokeDasharray: "3,3", strokeOpacity: 0.7 }),
      Plot.text(lines, { x: "x", frameAnchor: "top", dy: -14, text: "label", fill: "#8b92a1", fontSize: 11 }),
    ],
  });
}

export function renderSleepPanel(container: HTMLElement, days: DayRow[], stages: SleepStageRow[]): string {
  container.innerHTML = "";
  const coveredDays = days.filter((d) => d.iphone_health_covered_hours > 0);
  if (!coveredDays.length) {
    container.innerHTML = `<div class="empty-msg">No data</div>`;
    return "";
  }
  const averaged = coveredDays.length > 1;
  const label = (name: string) => (averaged ? `Avg ${name}` : name);
  const subtitle = averaged ? `Average of ${coveredDays.length} days` : "";

  const avg = (vals: Array<number | null>) => {
    const present = vals.filter((v): v is number => v != null);
    return present.length ? present.reduce((a, b) => a + b, 0) / present.length : null;
  };
  const sleepDays = coveredDays.filter((d) => d.sleep_secs != null && d.sleep_secs > 0);
  const avgSleep = avg(sleepDays.map((d) => d.sleep_secs));
  const avgRhr = avg(coveredDays.map((d) => d.resting_hr));
  const avgHrv = avg(coveredDays.map((d) => d.hrv_ms));
  const avgSteps = avg(coveredDays.map((d) => d.steps));

  const summary = document.createElement("div");
  summary.className = "kpi-grid";
  summary.innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">${label("Sleep")}</div>
      <div class="kpi-value">${formatDuration(avgSleep)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${label("Resting HR")}</div>
      <div class="kpi-value">${avgRhr != null ? `${Math.round(avgRhr)} bpm` : "—"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${label("HRV")}</div>
      <div class="kpi-value">${avgHrv != null ? `${Math.round(avgHrv)} ms` : "—"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${label("Steps")}</div>
      <div class="kpi-value">${avgSteps != null ? Math.round(avgSteps).toLocaleString() : "—"}</div>
    </div>
  `;
  container.appendChild(summary);

  const segments = toSegments(stages);
  if (!segments.length) return subtitle;
  const nights = [...new Set(segments.map((s) => s.night))].sort();
  const width = Math.max(400, container.clientWidth || 720);

  const body = document.createElement("div");
  body.className = "sleep-body";
  const wrap = document.createElement("div");
  wrap.className = "plot-wrap";
  wrap.appendChild(nights.length === 1 ? hypnogram(segments, width - 240) : nightRows(segments, nights, width - 240, stages));
  body.appendChild(wrap);
  body.appendChild(stageLegend(segments, nights.length));
  container.appendChild(body);
  return subtitle;
}
