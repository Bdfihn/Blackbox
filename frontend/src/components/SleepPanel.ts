import * as Plot from "@observablehq/plot";
import { formatDuration } from "../format";
import type { DayRow } from "../types";

export function renderSleepPanel(container: HTMLElement, days: DayRow[]): void {
  container.innerHTML = "";
  const coveredDays = days.filter((d) => d.iphone_health_covered_hours > 0);
  if (!coveredDays.length) {
    container.innerHTML = `<div class="empty-msg">No iPhone Health coverage for this range.</div>`;
    return;
  }

  const sleepDays = coveredDays.filter((d) => d.sleep_secs != null && d.sleep_secs > 0);
  const avgSleep = sleepDays.length
    ? sleepDays.reduce((acc, d) => acc + (d.sleep_secs ?? 0), 0) / sleepDays.length
    : null;
  const hrvDays = coveredDays.filter((d) => d.hrv_ms != null);
  const avgHrv = hrvDays.length
    ? Math.round(hrvDays.reduce((acc, d) => acc + (d.hrv_ms ?? 0), 0) / hrvDays.length)
    : null;
  const rhrDays = coveredDays.filter((d) => d.resting_hr != null);
  const avgRhr = rhrDays.length
    ? Math.round(rhrDays.reduce((acc, d) => acc + (d.resting_hr ?? 0), 0) / rhrDays.length)
    : null;
  const stepDays = coveredDays.filter((d) => d.steps != null);
  const avgSteps = stepDays.length
    ? Math.round(stepDays.reduce((acc, d) => acc + (d.steps ?? 0), 0) / stepDays.length)
    : null;

  const summary = document.createElement("div");
  summary.className = "kpi-grid";
  summary.innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Avg Sleep</div>
      <div class="kpi-value">${formatDuration(avgSleep)}</div>
      <div class="kpi-sub">${sleepDays.length} nights recorded</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Avg Resting HR</div>
      <div class="kpi-value">${avgRhr != null ? `${avgRhr} bpm` : "—"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Avg HRV</div>
      <div class="kpi-value">${avgHrv != null ? `${avgHrv} ms` : "—"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Avg Steps</div>
      <div class="kpi-value">${avgSteps != null ? avgSteps.toLocaleString() : "—"}</div>
    </div>
  `;
  container.appendChild(summary);

  const stageRows: Array<{ day: string; stage: string; hours: number }> = [];
  for (const d of days) {
    if (d.sleep_secs == null) continue;
    const deep = (d.sleep_deep_secs ?? 0) / 3600;
    const rem = (d.sleep_rem_secs ?? 0) / 3600;
    const core = (d.sleep_core_secs ?? 0) / 3600;
    const total = d.sleep_secs / 3600;
    if (deep + rem + core > 0) {
      if (deep > 0) stageRows.push({ day: d.logical_day, stage: "Deep", hours: Number(deep.toFixed(2)) });
      if (rem > 0) stageRows.push({ day: d.logical_day, stage: "REM", hours: Number(rem.toFixed(2)) });
      if (core > 0) stageRows.push({ day: d.logical_day, stage: "Core", hours: Number(core.toFixed(2)) });
    } else if (total > 0) {
      stageRows.push({ day: d.logical_day, stage: "Sleep", hours: Number(total.toFixed(2)) });
    }
  }

  if (!stageRows.length) return;

  const plot = Plot.plot({
    width: Math.max(400, container.clientWidth || 720),
    height: 220,
    marginLeft: 44,
    marginBottom: 34,
    x: { label: null, domain: days.map((d) => d.logical_day), tickFormat: (d) => String(d).slice(5) },
    y: { label: "Hours", grid: true },
    color: {
      domain: ["Deep", "REM", "Core", "Sleep"],
      range: ["#4338ca", "#6366f1", "#818cf8", "#6366f1"],
      legend: true,
    },
    marks: [
      Plot.barY(stageRows, {
        x: "day",
        y: "hours",
        fill: "stage",
        tip: true,
      }),
      Plot.ruleY([8], { stroke: "#475569", strokeDasharray: "4,4" }),
    ],
  });

  const wrap = document.createElement("div");
  wrap.className = "plot-wrap";
  wrap.appendChild(plot);
  container.appendChild(wrap);
}
