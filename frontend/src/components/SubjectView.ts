import * as Plot from "@observablehq/plot";
import { fetchSubjectDetail, fetchSubjects, mergeSubject, reassignAlias, updateSubject } from "../api";
import {
  CATEGORIES,
  CATEGORY_COLORS,
  SUBJECT_TYPES,
  escapeHtml,
  formatDuration,
  goTo,
  listDaysBetween,
} from "../format";
import { renderRangeBar, type RangeState } from "../range";
import type { HealthInfo, SubjectDetail, SubjectSummary } from "../types";
import { openActivityDrawer } from "./ActivityDrawer";

function options(values: string[], selected: string): string {
  return values.map((v) => `<option value="${v}" ${v === selected ? "selected" : ""}>${v}</option>`).join("");
}

function subjectOptions(subjects: SubjectSummary[], exclude: number, placeholder: string): string {
  return (
    `<option value="" selected disabled>${placeholder}</option>` +
    subjects
      .filter((s) => s.id !== exclude)
      .map((s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`)
      .join("")
  );
}

function dateOnly(local: string | null): string {
  return local ? local.slice(0, 10) : "—";
}

function dailyChart(container: HTMLElement, detail: SubjectDetail, days: string[], timed: boolean, color: string): void {
  const byDay = new Map(detail.days.map((d) => [d.logical_day, d]));
  const data = days.map((day) => {
    const d = byDay.get(day);
    return { day, value: d ? (timed ? d.secs / 3600 : d.events) : 0, label: d ? (timed ? formatDuration(d.secs) : `${d.events}`) : "none" };
  });
  container.appendChild(
    Plot.plot({
      width: Math.max(300, container.clientWidth || 440),
      height: 200,
      marginLeft: 40,
      marginBottom: 30,
      x: { type: "band", label: null, tickFormat: (d: string) => d.slice(5), padding: 0.2 },
      y: { label: timed ? "Hours" : "Events", labelArrow: "none", grid: true },
      marks: [Plot.barY(data, { x: "day", y: "value", fill: color, rx: 3, title: (d) => `${d.day}: ${d.label}` })],
    })
  );
}

function hourChart(container: HTMLElement, hours: number[], boundaryHour: number, color: string): void {
  const order = Array.from({ length: 24 }, (_, i) => (i + boundaryHour) % 24);
  const data = order.map((h) => ({ hour: `${String(h).padStart(2, "0")}:00`, secs: hours[h] ?? 0 }));
  container.appendChild(
    Plot.plot({
      width: Math.max(300, container.clientWidth || 440),
      height: 200,
      marginLeft: 40,
      marginBottom: 30,
      x: { type: "band", domain: data.map((d) => d.hour), label: null, tickFormat: (d: string, i: number) => (i % 3 === 0 ? d : ""), padding: 0.15 },
      y: { label: "Hours", labelArrow: "none", grid: true },
      marks: [
        Plot.barY(data, { x: "hour", y: (d) => d.secs / 3600, fill: color, rx: 2, title: (d) => `${d.hour}: ${formatDuration(d.secs)}` }),
      ],
    })
  );
}

function render(root: HTMLElement, detail: SubjectDetail, subjects: SubjectSummary[], range: RangeState, health: HealthInfo): void {
  const days = listDaysBetween(range.start, range.end);
  const totalSecs = detail.days.reduce((a, d) => a + d.secs, 0);
  const totalEvents = detail.days.reduce((a, d) => a + d.events, 0);
  const timed = totalSecs > 0 || totalEvents === 0;
  const color = CATEGORY_COLORS[detail.category] ?? CATEGORY_COLORS.other;
  const mainCount = detail.activities.filter((a) => a.role === "main").length;

  const body = root.querySelector("#subject-body") as HTMLElement;
  body.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div>
          <div class="subject-name">${escapeHtml(detail.name)}</div>
          <div class="card-sub">${escapeHtml(detail.type)} · ${escapeHtml(detail.category)} · first seen ${dateOnly(detail.first_seen)} · last seen ${dateOnly(detail.last_seen)}</div>
        </div>
      </div>
      <div class="drawer-row" style="flex-wrap:wrap">
        <input type="text" id="subject-name" value="${escapeHtml(detail.name)}" style="flex:1;min-width:160px">
        <select id="subject-type">${options(SUBJECT_TYPES, detail.type)}</select>
        <select id="subject-category">${options(CATEGORIES, detail.category)}</select>
        <button class="btn" id="subject-save">Save</button>
        <select id="merge-target">${subjectOptions(subjects, detail.id, "Merge into…")}</select>
        <button class="btn" id="subject-merge">Merge</button>
      </div>
    </div>

    <div class="kpi-grid">
      <div class="kpi-card"><div class="kpi-label">${timed ? "Time" : "Events"} in range</div><div class="kpi-value">${timed ? formatDuration(totalSecs) : totalEvents}</div></div>
      <div class="kpi-card"><div class="kpi-label">Days with it</div><div class="kpi-value">${detail.days.length} of ${days.length}</div></div>
      <div class="kpi-card"><div class="kpi-label">Per day it appeared</div><div class="kpi-value">${
        detail.days.length ? (timed ? formatDuration(totalSecs / detail.days.length) : (totalEvents / detail.days.length).toFixed(1)) : "—"
      }</div></div>
      <div class="kpi-card"><div class="kpi-label">Activities</div><div class="kpi-value">${detail.activities.length}</div><div class="kpi-sub">${mainCount} as the main subject</div></div>
    </div>

    <div class="two-col">
      <div class="card"><div class="card-header"><div class="card-title">By day</div></div><div id="subject-daily" class="plot-wrap"></div></div>
      <div class="card"><div class="card-header"><div class="card-title">Time of day</div></div><div id="subject-hours" class="plot-wrap"></div></div>
    </div>

    <div class="card">
      <div class="card-header"><div class="card-title">Activities</div><div class="card-sub">Click to inspect or retitle</div></div>
      ${
        detail.activities.length
          ? `<table class="data-table activity-table"><tbody>${detail.activities
              .map(
                (a) => `<tr data-activity="${a.id}">
                  <td>${a.logical_day}</td>
                  <td>${a.start_local.slice(11, 16)}–${a.end_local.slice(11, 16)}</td>
                  <td>${escapeHtml(a.role === "main" ? a.title : `${a.title} (alongside ${a.main_subject})`)}</td>
                  <td class="num">${formatDuration(a.duration_secs)}</td>
                </tr>`
              )
              .join("")}</tbody></table>`
          : `<div class="empty-msg">No activities in this range.</div>`
      }
    </div>

    <div class="card">
      <div class="card-header"><div class="card-title">Identifiers</div><div class="card-sub">What the sources reported. Move one out if it doesn't belong here.</div></div>
      <table class="data-table"><tbody>${detail.aliases
        .map(
          (a, i) => `<tr>
            <td><code>${escapeHtml(a.identifier)}</code></td>
            <td class="muted">${escapeHtml(a.proposed_by)}</td>
            <td class="num">${a.total_secs ? formatDuration(a.total_secs) : `${a.events} events`}</td>
            <td class="num"><select class="alias-move" data-alias="${i}">${subjectOptions(subjects, detail.id, "Move to…")}</select></td>
          </tr>`
        )
        .join("")}</tbody></table>
    </div>
  `;

  dailyChart(body.querySelector("#subject-daily") as HTMLElement, detail, days, timed, color);
  hourChart(body.querySelector("#subject-hours") as HTMLElement, detail.hours, health.day_boundary_hour, color);

  const reload = () => void mountSubject(root, health, range, detail.id);
  body.querySelector("#subject-save")?.addEventListener("click", async () => {
    await updateSubject(detail.id, {
      name: (body.querySelector("#subject-name") as HTMLInputElement).value.trim(),
      type: (body.querySelector("#subject-type") as HTMLSelectElement).value,
      category: (body.querySelector("#subject-category") as HTMLSelectElement).value,
    });
    reload();
  });
  body.querySelector("#subject-merge")?.addEventListener("click", async () => {
    const select = body.querySelector("#merge-target") as HTMLSelectElement;
    const target = Number(select.value);
    const targetName = select.selectedOptions[0]?.textContent ?? "";
    if (!target || !confirm(`Merge ${detail.name} into ${targetName}? Its identifiers move over and past activities are rebuilt.`)) return;
    await mergeSubject(detail.id, target);
    goTo(`#/subject/${target}`);
  });
  body.querySelectorAll<HTMLSelectElement>("select[data-alias]").forEach((select) =>
    select.addEventListener("change", async () => {
      const alias = detail.aliases[Number(select.dataset.alias)];
      const targetName = select.selectedOptions[0]?.textContent ?? "";
      if (!confirm(`Move ${alias.identifier} to ${targetName}? Past activities are rebuilt.`)) {
        select.value = "";
        return;
      }
      await reassignAlias(alias.identifier, { subject_id: Number(select.value) });
      reload();
    })
  );
  body.querySelectorAll<HTMLElement>("[data-activity]").forEach((row) =>
    row.addEventListener("click", () => void openActivityDrawer(document.body, Number(row.dataset.activity), reload))
  );
}

export async function mountSubject(root: HTMLElement, health: HealthInfo, range: RangeState, subjectId: number): Promise<void> {
  root.innerHTML = `<div id="range-bar"></div><div id="subject-body"><div class="empty-msg">Loading…</div></div>`;
  renderRangeBar(root.querySelector("#range-bar") as HTMLElement, range);
  const bodyEl = root.querySelector("#subject-body") as HTMLElement;
  try {
    const [detail, subjects] = await Promise.all([fetchSubjectDetail(subjectId, range.start, range.end), fetchSubjects()]);
    if (!bodyEl.isConnected) return;
    render(root, detail, subjects, range, health);
  } catch {
    if (!bodyEl.isConnected) return;
    bodyEl.innerHTML = `<div class="empty-msg">This subject no longer exists. It may have been merged into another.</div>`;
  }
}
