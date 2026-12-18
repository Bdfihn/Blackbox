import * as Plot from "@observablehq/plot";
import { fetchDashboard } from "../api";
import { formatClock, formatDuration, listDaysBetween, mean, stdev } from "../format";
import { renderRangeBar, type RangeState } from "../range";
import type { DayRow } from "../types";
import { renderSleepStages } from "./SleepPanel";

function kpi(label: string, value: string, sub = ""): string {
  return `<div class="kpi-card"><div class="kpi-label">${label}</div><div class="kpi-value">${value}</div>${
    sub ? `<div class="kpi-sub">${sub}</div>` : ""
  }</div>`;
}

function averaged(values: Array<number | null>, fmt: (v: number) => string): string {
  const v = mean(values);
  return v == null ? "—" : fmt(v);
}

function spread(hours: number | null): string {
  return hours == null ? "" : `±${formatDuration(hours * 3600)} night to night`;
}

function trend(container: HTMLElement, days: DayRow[], allDays: string[], key: "resting_hr" | "hrv_ms", unit: string): void {
  const points = days.filter((d) => d[key] != null).map((d) => ({ day: d.logical_day, value: d[key] as number }));
  if (points.length < 2) {
    container.innerHTML = `<div class="empty-msg">${
      points.length ? `${Math.round(points[0].value)} ${unit} on ${points[0].day}. A trend needs at least two days.` : "No readings in this range."
    }</div>`;
    return;
  }
  container.appendChild(
    Plot.plot({
      width: Math.max(300, container.clientWidth || 440),
      height: 180,
      marginLeft: 44,
      marginBottom: 30,
      x: { type: "band", domain: allDays, label: null, tickFormat: (d: string) => d.slice(5), padding: 0.2 },
      y: { label: unit, labelArrow: "none", grid: true, zero: false, nice: true },
      marks: [
        Plot.line(points, { x: "day", y: "value", stroke: "#93c5fd", strokeWidth: 2 }),
        Plot.dot(points, { x: "day", y: "value", fill: "#93c5fd", r: 4, title: (d) => `${d.day}: ${Math.round(d.value)} ${unit}` }),
      ],
    })
  );
}

export async function mountSleepView(root: HTMLElement, range: RangeState): Promise<void> {
  root.innerHTML = `
    <div id="range-bar"></div>
    <div id="sleep-kpis" class="kpi-grid"></div>
    <div class="card">
      <div class="card-header"><div class="card-title">Nights</div></div>
      <div id="sleep-nights"><div class="empty-msg">Loading…</div></div>
    </div>
    <div class="two-col">
      <div class="card"><div class="card-header"><div class="card-title">Resting heart rate</div></div><div id="trend-rhr" class="plot-wrap"></div></div>
      <div class="card"><div class="card-header"><div class="card-title">Heart rate variability</div></div><div id="trend-hrv" class="plot-wrap"></div></div>
    </div>
  `;
  renderRangeBar(root.querySelector("#range-bar") as HTMLElement, range);
  const kpisEl = root.querySelector("#sleep-kpis") as HTMLElement;
  const data = await fetchDashboard({ start: range.start, end: range.end });
  if (!kpisEl.isConnected) return;
  const covered = data.days.filter((d) => d.iphone_health_covered_hours > 0);
  const nights = covered.filter((d) => d.sleep_secs);
  kpisEl.innerHTML = covered.length
    ? [
        kpi("Sleep per night", formatDuration(mean(nights.map((d) => d.sleep_secs))), `${nights.length} nights recorded`),
        kpi("Bedtime", formatClock(mean(nights.map((d) => d.bedtime_hour))), spread(stdev(nights.map((d) => d.bedtime_hour)))),
        kpi("Wake time", formatClock(mean(nights.map((d) => d.wake_hour))), spread(stdev(nights.map((d) => d.wake_hour)))),
        kpi("Resting HR", averaged(covered.map((d) => d.resting_hr), (v) => `${Math.round(v)} bpm`)),
        kpi("HRV", averaged(covered.map((d) => d.hrv_ms), (v) => `${Math.round(v)} ms`)),
        kpi("Steps per day", averaged(covered.map((d) => d.steps), (v) => Math.round(v).toLocaleString())),
      ].join("")
    : `<div class="empty-msg">No iPhone Health data for this range. The phone's backup is the source, so data appears after the next backup.</div>`;
  renderSleepStages(root.querySelector("#sleep-nights") as HTMLElement, data.sleep_stages);
  const allDays = listDaysBetween(range.start, range.end);
  trend(root.querySelector("#trend-rhr") as HTMLElement, covered, allDays, "resting_hr", "bpm");
  trend(root.querySelector("#trend-hrv") as HTMLElement, covered, allDays, "hrv_ms", "ms");
}
