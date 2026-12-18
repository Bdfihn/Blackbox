import * as Plot from "@observablehq/plot";
import { formatDuration } from "../format";
import type { SleepStageRow } from "../types";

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
  el.innerHTML = `<div class="kpi-label">${nights === 1 ? "This night" : `Average of ${nights} nights`}</div>` + STAGES.map((stage) => {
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

function hourTicks([lo, hi]: [number, number], maxTicks: number): number[] {
  const step = Math.max(1, Math.ceil((hi - lo) / maxTicks));
  const ticks: number[] = [];
  for (let h = lo; h <= hi; h += step) ticks.push(h);
  return ticks;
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
    x: { domain: xDomain(segments), tickFormat: clockTick, ticks: hourTicks(xDomain(segments), 8), label: null },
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

function nightLabel(night: string): string {
  return new Date(`${night}T12:00:00`).toLocaleDateString(undefined, { weekday: "short", month: "numeric", day: "numeric" });
}

function nightRows(segments: Segment[], nights: string[], width: number): Element {
  const totals = nights.map((night) => {
    const own = segments.filter((s) => s.night === night);
    return {
      night,
      x: Math.max(...own.map((s) => s.x2)),
      label: formatDuration(own.filter((s) => s.stage !== "Awake").reduce((a, s) => a + s.secs, 0)),
    };
  });
  return Plot.plot({
    width,
    height: Math.max(120, nights.length * 26 + 40),
    marginLeft: 84,
    marginRight: 56,
    marginBottom: 30,
    x: { domain: xDomain(segments), tickFormat: clockTick, ticks: hourTicks(xDomain(segments), 12), label: null, grid: true },
    y: { domain: nights, label: null, tickSize: 0, padding: 0.3, tickFormat: nightLabel },
    marks: [
      Plot.barX(segments, {
        x1: "x1",
        x2: "x2",
        y: "night",
        fill: (d: Segment) => STAGE_COLORS[d.stage],
        title: stageTip,
      }),
      Plot.text(totals, { x: "x", y: "night", text: "label", dx: 6, textAnchor: "start", fill: "#cbd5e1" }),
    ],
  });
}

export function renderSleepStages(container: HTMLElement, stages: SleepStageRow[]): void {
  container.innerHTML = "";
  const segments = toSegments(stages);
  if (!segments.length) {
    container.innerHTML = `<div class="empty-msg">No sleep stages recorded in this range.</div>`;
    return;
  }
  const nights = [...new Set(segments.map((s) => s.night))].sort();
  const width = Math.max(400, container.clientWidth || 720);

  const body = document.createElement("div");
  body.className = "sleep-body";
  const wrap = document.createElement("div");
  wrap.className = "plot-wrap";
  wrap.appendChild(nights.length === 1 ? hypnogram(segments, width - 240) : nightRows(segments, nights, width - 240));
  body.appendChild(wrap);
  body.appendChild(stageLegend(segments, nights.length));
  container.appendChild(body);
}
