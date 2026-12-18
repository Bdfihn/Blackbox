import { fetchDashboard } from "../api";
import { addDays, CATEGORY_COLORS, formatDuration } from "../format";
import type { DashboardResponse, HealthInfo } from "../types";
import { renderCategoryChart, renderEntityChart } from "./BreakdownCharts";
import { openSegmentDrawer } from "./SegmentDrawer";
import { renderSleepPanel } from "./SleepPanel";
import { renderTimelinePlot } from "./TimelinePlot";

type Preset = "day" | "week" | "month" | "custom";

export class DashboardView {
  private root: HTMLElement;
  private health: HealthInfo;
  private preset: Preset = "week";
  private startDay: string;
  private endDay: string;
  private category = "";
  private entityId: number | null = null;
  private zoomDomain: [number, number] = [0, 24];
  private tooltipEl: HTMLElement;
  private lastData: DashboardResponse | null = null;

  constructor(root: HTMLElement, health: HealthInfo, tooltipEl: HTMLElement) {
    this.root = root;
    this.health = health;
    this.tooltipEl = tooltipEl;
    this.endDay = health.today;
    this.startDay = addDays(health.today, -6);
  }

  async mount(): Promise<void> {
    this.renderShell();
    await this.load();
  }

  private applyPreset(preset: Preset): void {
    this.preset = preset;
    const anchor = this.endDay || this.health.today;
    if (preset === "day") {
      this.startDay = anchor;
      this.endDay = anchor;
    } else if (preset === "week") {
      this.endDay = anchor;
      this.startDay = addDays(anchor, -6);
    } else if (preset === "month") {
      this.endDay = anchor;
      this.startDay = addDays(anchor, -29);
    }
    this.renderShell();
    void this.load();
  }

  private stepRange(direction: -1 | 1): void {
    const span =
      this.preset === "day" ? 1 : this.preset === "week" ? 7 : this.preset === "month" ? 30 : 7;
    this.startDay = addDays(this.startDay, direction * span);
    this.endDay = addDays(this.endDay, direction * span);
    this.renderShell();
    void this.load();
  }

  private renderShell(): void {
    this.root.innerHTML = `
      <div class="controls-bar">
        <div class="btn-group">
          <button data-preset="day" class="${this.preset === "day" ? "active" : ""}">Day</button>
          <button data-preset="week" class="${this.preset === "week" ? "active" : ""}">Week</button>
          <button data-preset="month" class="${this.preset === "month" ? "active" : ""}">Month</button>
          <button data-preset="custom" class="${this.preset === "custom" ? "active" : ""}">Custom</button>
        </div>

        <button class="btn" id="step-prev">&lt;</button>
        <input type="date" id="date-start" value="${this.startDay}">
        <span style="color:#8b92a1">to</span>
        <input type="date" id="date-end" value="${this.endDay}">
        <button class="btn" id="step-next">&gt;</button>

        <select id="filter-category">
          <option value="">All categories</option>
          ${Object.keys(CATEGORY_COLORS)
            .filter((c) => c !== "uncategorized")
            .map((c) => `<option value="${c}" ${this.category === c ? "selected" : ""}>${c}</option>`)
            .join("")}
        </select>

        <select id="filter-entity">
          <option value="">All entities</option>
          ${(this.lastData?.filter_entities ?? [])
            .map(
              (e) =>
                `<option value="${e.entity_id}" ${this.entityId === e.entity_id ? "selected" : ""}>${e.entity_name}</option>`
            )
            .join("")}
        </select>

        ${
          this.category || this.entityId != null
            ? `<button class="btn" id="clear-filters">Clear filters</button>`
            : ""
        }
      </div>

      <div id="dash-kpis" class="kpi-grid"></div>

      <div class="card">
        <div class="card-header">
          <div>
            <div class="card-title">Segment Timeline</div>
            <div class="card-sub" id="timeline-sub">04:00 to 04:00 · Shift/Ctrl+Scroll to zoom · Click a segment to inspect or relabel</div>
          </div>
          <div class="btn-group">
            <button data-zoom="0,24">24h</button>
            <button data-zoom="0,8">04–12</button>
            <button data-zoom="8,16">12–20</button>
            <button data-zoom="16,24">20–04</button>
          </div>
        </div>
        <div id="timeline-plot" class="plot-wrap"></div>
        <div id="timeline-legend" class="legend"></div>
      </div>

      <div class="two-col">
        <div class="card">
          <div class="card-header">
            <div class="card-title">Totals by Category</div>
            <div class="card-sub">Click a bar to filter</div>
          </div>
          <div id="category-chart" class="plot-wrap"></div>
        </div>
        <div class="card">
          <div class="card-header">
            <div class="card-title">Totals by Entity</div>
            <div class="card-sub">Click a bar to filter</div>
          </div>
          <div id="entity-chart" class="plot-wrap"></div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div class="card-title">Sleep &amp; Health</div>
          <div class="card-sub">Null on uncovered days · never zero-filled</div>
        </div>
        <div id="sleep-panel"></div>
      </div>

      <div id="diary-panel"></div>
    `;

    this.root.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.applyPreset(btn.getAttribute("data-preset") as Preset);
      });
    });

    this.root.querySelector("#step-prev")?.addEventListener("click", () => this.stepRange(-1));
    this.root.querySelector("#step-next")?.addEventListener("click", () => this.stepRange(1));

    const startInput = this.root.querySelector("#date-start") as HTMLInputElement;
    const endInput = this.root.querySelector("#date-end") as HTMLInputElement;
    const onDateChange = () => {
      this.preset = "custom";
      this.startDay = startInput.value;
      this.endDay = endInput.value;
      this.renderShell();
      void this.load();
    };
    startInput.addEventListener("change", onDateChange);
    endInput.addEventListener("change", onDateChange);

    this.root.querySelector("#filter-category")?.addEventListener("change", (ev) => {
      this.category = (ev.target as HTMLSelectElement).value;
      void this.load();
    });

    this.root.querySelector("#filter-entity")?.addEventListener("change", (ev) => {
      const val = (ev.target as HTMLSelectElement).value;
      this.entityId = val ? Number(val) : null;
      void this.load();
    });

    this.root.querySelector("#clear-filters")?.addEventListener("click", () => {
      this.category = "";
      this.entityId = null;
      this.renderShell();
      void this.load();
    });

    this.root.querySelectorAll("[data-zoom]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [a, b] = (btn.getAttribute("data-zoom") || "0,24").split(",").map(Number);
        this.zoomDomain = [a, b];
        this.renderCharts();
      });
    });
  }

  async load(): Promise<void> {
    const data = await fetchDashboard({
      start: this.startDay,
      end: this.endDay,
      category: this.category || undefined,
      entity_id: this.entityId,
    });
    this.lastData = data;
    const entitySelect = this.root.querySelector("#filter-entity") as HTMLSelectElement | null;
    if (entitySelect) {
      entitySelect.innerHTML =
        `<option value="">All entities</option>` +
        data.filter_entities
          .map(
            (e) =>
              `<option value="${e.entity_id}" ${this.entityId === e.entity_id ? "selected" : ""}>${e.entity_name}</option>`
          )
          .join("");
    }
    this.renderKpis(data);
    this.renderCharts();
    this.renderDiaries(data);
  }

  private renderKpis(data: DashboardResponse): void {
    const el = this.root.querySelector("#dash-kpis");
    if (!el) return;
    const awCovered = data.days.filter((d) => d.aw_covered_hours > 0);
    const totalActive = awCovered.length
      ? awCovered.reduce((acc, d) => acc + (d.active_secs ?? 0), 0)
      : null;
    const totalAwHours = data.days.reduce((acc, d) => acc + d.aw_covered_hours, 0);

    const gitCovered = data.days.filter((d) => d.git_covered_hours > 0);
    const totalCommits = gitCovered.length
      ? gitCovered.reduce((acc, d) => acc + (d.commits ?? 0), 0)
      : null;

    const sleepDays = data.days.filter((d) => d.iphone_health_covered_hours > 0 && d.sleep_secs != null);
    const avgSleep = sleepDays.length
      ? sleepDays.reduce((acc, d) => acc + (d.sleep_secs ?? 0), 0) / sleepDays.length
      : null;

    const aiDays = data.days.filter((d) => d.claude_code_covered_hours + d.agy_covered_hours > 0);
    const totalAi = aiDays.length
      ? aiDays.reduce((acc, d) => acc + (d.ai_sessions ?? 0), 0)
      : null;

    el.innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">Active PC Time</div>
        <div class="kpi-value">${formatDuration(totalActive)}</div>
        <div class="kpi-sub">${totalAwHours.toFixed(1)}h AW covered</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Avg Sleep</div>
        <div class="kpi-value">${formatDuration(avgSleep)}</div>
        <div class="kpi-sub">${sleepDays.length} nights covered</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Git Commits</div>
        <div class="kpi-value">${totalCommits != null ? totalCommits : "—"}</div>
        <div class="kpi-sub">${gitCovered.length} days covered</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">AI Sessions</div>
        <div class="kpi-value">${totalAi != null ? totalAi : "—"}</div>
        <div class="kpi-sub">${data.segments.length} segments shown</div>
      </div>
    `;
  }

  private renderCharts(): void {
    if (!this.lastData) return;
    const timelineEl = this.root.querySelector("#timeline-plot") as HTMLElement | null;
    if (timelineEl) {
      renderTimelinePlot(timelineEl, {
        startDay: this.startDay,
        endDay: this.endDay,
        today: this.health.today,
        boundaryHour: this.health.day_boundary_hour,
        segments: this.lastData.segments,
        coverage: this.lastData.coverage,
        zoomDomain: this.zoomDomain,
        onZoomChange: (next) => {
          this.zoomDomain = next;
          this.renderCharts();
        },
        onSelectSegment: (id) => {
          void openSegmentDrawer(document.body, id, () => void this.load());
        },
        tooltipEl: this.tooltipEl,
      });
    }

    const legendEl = this.root.querySelector("#timeline-legend");
    if (legendEl) {
      legendEl.innerHTML =
        `<span class="legend-item"><span class="legend-dot" style="background:#1a1d24;border:1px dashed #2b303c"></span>no data</span>` +
        Object.entries(CATEGORY_COLORS)
          .filter(([k]) => k !== "uncategorized")
          .map(
            ([cat, col]) =>
              `<span class="legend-item" data-cat="${cat}"><span class="legend-dot" style="background:${col}"></span>${cat}</span>`
          )
          .join("");
      legendEl.querySelectorAll("[data-cat]").forEach((item) => {
        item.addEventListener("click", () => {
          const cat = item.getAttribute("data-cat") || "";
          this.category = this.category === cat ? "" : cat;
          this.renderShell();
          void this.load();
        });
      });
    }

    const catEl = this.root.querySelector("#category-chart") as HTMLElement | null;
    if (catEl) {
      renderCategoryChart(catEl, this.lastData.category_totals, this.category, (cat) => {
        this.category = cat;
        this.renderShell();
        void this.load();
      });
    }

    const entEl = this.root.querySelector("#entity-chart") as HTMLElement | null;
    if (entEl) {
      renderEntityChart(entEl, this.lastData.entity_totals, this.entityId, (id) => {
        this.entityId = id;
        this.renderShell();
        void this.load();
      });
    }

    const sleepEl = this.root.querySelector("#sleep-panel") as HTMLElement | null;
    if (sleepEl) {
      renderSleepPanel(sleepEl, this.lastData.days);
    }
  }

  private renderDiaries(data: DashboardResponse): void {
    const el = this.root.querySelector("#diary-panel");
    if (!el) return;
    if (!data.diaries.length) {
      el.innerHTML = "";
      return;
    }
    el.innerHTML = `
      <div class="card">
        <div class="card-header">
          <div class="card-title">Daily Diaries (${data.diaries.length})</div>
        </div>
        ${data.diaries
          .map(
            (d) => `
          <details style="margin-bottom:10px" ${data.diaries.length === 1 ? "open" : ""}>
            <summary style="cursor:pointer;font-weight:500;font-size:13px">${d.logical_day}</summary>
            <div style="white-space:pre-wrap;color:#cbd5e1;font-size:13px;line-height:1.6;margin-top:8px">${escapeHtml(d.content)}</div>
          </details>`
          )
          .join("")}
      </div>
    `;
  }
}

function escapeHtml(raw: string): string {
  return raw.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
