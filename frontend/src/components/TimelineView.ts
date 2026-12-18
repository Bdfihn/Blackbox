import { fetchDashboard } from "../api";
import { CATEGORY_COLORS, formatOffsetTick } from "../format";
import { renderRangeBar, type RangeState } from "../range";
import type { DashboardResponse, HealthInfo } from "../types";
import { openActivityDrawer } from "./ActivityDrawer";
import { renderTimelinePlot } from "./TimelinePlot";

let zoomDomain: [number, number] = [0, 24];

function legendHtml(selected: string): string {
  return (
    `<span class="legend-item"><span class="legend-dot" style="background:#1a1d24;border:1px dashed #2b303c"></span>no data</span>` +
    Object.entries(CATEGORY_COLORS)
      .filter(([k]) => k !== "uncategorized")
      .map(
        ([cat, col]) =>
          `<span class="legend-item ${selected && selected !== cat ? "dimmed" : ""}" data-cat="${cat}"><span class="legend-dot" style="background:${col}"></span>${cat}</span>`
      )
      .join("")
  );
}

export async function mountTimeline(
  root: HTMLElement,
  health: HealthInfo,
  range: RangeState,
  tooltipEl: HTMLElement
): Promise<void> {
  root.innerHTML = `
    <div id="range-bar"></div>
    <div class="card">
      <div class="card-header">
        <div>
          <div class="card-title">Timeline</div>
          <div class="card-sub">${formatOffsetTick(0, health.day_boundary_hour)} to ${formatOffsetTick(0, health.day_boundary_hour)} · Shift/Ctrl+Scroll to zoom · Click an activity to inspect or retitle</div>
        </div>
      </div>
      <div id="timeline-plot" class="plot-wrap"><div class="empty-msg">Loading…</div></div>
      <div id="timeline-legend" class="legend">${legendHtml(range.category)}</div>
    </div>
  `;
  renderRangeBar(root.querySelector("#range-bar") as HTMLElement, range, { category: true });
  root.querySelectorAll<HTMLElement>("[data-cat]").forEach((item) =>
    item.addEventListener("click", () => range.setCategory(range.category === item.dataset.cat ? "" : item.dataset.cat ?? ""))
  );

  const plotEl = root.querySelector("#timeline-plot") as HTMLElement;
  const data = await fetchDashboard({ start: range.start, end: range.end, category: range.category || undefined });
  if (!plotEl.isConnected) return;
  const draw = (current: DashboardResponse) =>
    renderTimelinePlot(plotEl, {
      startDay: range.start,
      endDay: range.end,
      today: health.today,
      boundaryHour: health.day_boundary_hour,
      activities: current.activities,
      coverage: current.coverage,
      zoomDomain,
      onZoomChange: (next) => {
        zoomDomain = next;
        draw(current);
      },
      onSelectActivity: (id) => {
        void openActivityDrawer(document.body, id, () => void mountTimeline(root, health, range, tooltipEl));
      },
      tooltipEl,
    });
  draw(data);
}
