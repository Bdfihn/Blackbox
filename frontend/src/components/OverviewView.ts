import { fetchDashboard, streamSummary } from "../api";
import { escapeHtml, formatDuration, goTo, mean } from "../format";
import { renderRangeBar, type RangeState } from "../range";
import type { BaselineChanges, DashboardResponse } from "../types";
import { renderCategoryChart, renderSubjectChart } from "./BreakdownCharts";

function kpis(data: DashboardResponse): string {
  const pc = data.days.filter((d) => d.active_secs != null);
  const nights = data.days.filter((d) => d.sleep_secs);
  const git = data.days.filter((d) => d.commits != null);
  const ai = data.days.filter((d) => d.ai_sessions != null);
  const card = (label: string, value: string, sub: string) =>
    `<div class="kpi-card"><div class="kpi-label">${label}</div><div class="kpi-value">${value}</div><div class="kpi-sub">${sub}</div></div>`;
  return [
    card("PC time per day", formatDuration(mean(pc.map((d) => d.active_secs))), `${pc.length} days tracked`),
    card("Sleep per night", formatDuration(mean(nights.map((d) => d.sleep_secs))), `${nights.length} nights tracked`),
    card("Commits", git.length ? String(git.reduce((a, d) => a + (d.commits ?? 0), 0)) : "—", `${git.length} days tracked`),
    card("AI sessions", ai.length ? String(ai.reduce((a, d) => a + (d.ai_sessions ?? 0), 0)) : "—", `${ai.length} days tracked`),
  ].join("");
}

function changesHtml(changes: BaselineChanges, start: string): string {
  if (!changes.enough_history) {
    return `<div class="empty-msg">Comparing needs at least a week of tracked days in the four weeks before ${start}. There ${
      changes.baseline_days === 1 ? "is 1" : `are ${changes.baseline_days}`
    } so far.</div>`;
  }
  if (!changes.changes.length) {
    return `<div class="empty-msg">Nothing stands out against the previous four weeks.</div>`;
  }
  return `<div class="change-list">${changes.changes
    .map(
      (c) => `
      <div class="change-row" ${c.subject_id != null ? `data-subject="${c.subject_id}"` : ""}>
        <span class="change-label">${escapeHtml(c.label)}</span>
        <span class="change-now">${escapeHtml(c.range_text)}</span>
        <span class="change-diff">${escapeHtml(c.diff_text)}</span>
        <span class="change-usual">usually ${escapeHtml(c.baseline_text)}</span>
      </div>`
    )
    .join("")}</div>`;
}

async function writeSummary(card: HTMLElement, range: RangeState): Promise<void> {
  const out = card.querySelector(".summary-text") as HTMLElement;
  const facts = card.querySelector(".summary-facts") as HTMLElement;
  const button = card.querySelector("button") as HTMLButtonElement;
  button.disabled = true;
  out.textContent = "";
  out.classList.add("streaming");
  try {
    for await (const ev of streamSummary(range.start, range.end)) {
      if (ev.type === "facts" && ev.text) {
        facts.innerHTML = `<details><summary>Figures given to the model</summary><pre>${escapeHtml(ev.text)}</pre></details>`;
      } else if (ev.type === "token" && ev.text) {
        out.textContent += ev.text;
      } else if (ev.type === "error") {
        out.textContent = `The summary failed: ${ev.error ?? "unknown error"}`;
      }
    }
  } catch (err) {
    out.textContent = `The summary failed: ${String(err)}`;
  } finally {
    out.classList.remove("streaming");
    button.disabled = false;
    button.textContent = "Rewrite";
  }
}

export async function mountOverview(root: HTMLElement, range: RangeState): Promise<void> {
  root.innerHTML = `
    <div id="range-bar"></div>
    <div id="overview-kpis" class="kpi-grid"></div>
    <div class="two-col">
      <div class="card" id="summary-card">
        <div class="card-header">
          <div class="card-title">Summary</div>
          <button class="btn">Write summary</button>
        </div>
        <div class="summary-text muted">Written on request from this range's activities and day measures.</div>
        <div class="summary-facts"></div>
      </div>
      <div class="card">
        <div class="card-header">
          <div class="card-title">What changed</div>
          <div class="card-sub">Against the previous four weeks</div>
        </div>
        <div id="overview-changes"><div class="empty-msg">Loading…</div></div>
      </div>
    </div>
    <div class="two-col">
      <div class="card">
        <div class="card-header">
          <div class="card-title">Totals by Category</div>
          <div class="card-sub">Click to see it on the timeline</div>
        </div>
        <div id="category-chart" class="plot-wrap"></div>
      </div>
      <div class="card">
        <div class="card-header">
          <div class="card-title">Totals by Subject</div>
          <div class="card-sub">Click to open</div>
        </div>
        <div id="subject-chart" class="plot-wrap"></div>
      </div>
    </div>
  `;
  renderRangeBar(root.querySelector("#range-bar") as HTMLElement, range);
  const summaryCard = root.querySelector("#summary-card") as HTMLElement;
  summaryCard.querySelector("button")?.addEventListener("click", () => {
    summaryCard.querySelector(".summary-text")?.classList.remove("muted");
    void writeSummary(summaryCard, range);
  });

  const kpisEl = root.querySelector("#overview-kpis") as HTMLElement;
  const data = await fetchDashboard({ start: range.start, end: range.end });
  if (!kpisEl.isConnected) return;
  kpisEl.innerHTML = kpis(data);

  const changesEl = root.querySelector("#overview-changes") as HTMLElement;
  changesEl.innerHTML = changesHtml(data.changes, range.start);
  changesEl.querySelectorAll<HTMLElement>("[data-subject]").forEach((row) =>
    row.addEventListener("click", () => goTo(`#/subject/${row.dataset.subject}`))
  );

  renderCategoryChart(root.querySelector("#category-chart") as HTMLElement, data.category_totals, (category) => {
    range.category = category;
    goTo("#/timeline");
  });
  renderSubjectChart(root.querySelector("#subject-chart") as HTMLElement, data.subject_totals, (id) =>
    goTo(`#/subject/${id}`)
  );
}
