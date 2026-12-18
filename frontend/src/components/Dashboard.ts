import { fetchDashboard } from "../api";
import { addDays, CATEGORY_COLORS } from "../format";
import type { DashboardResponse, HealthInfo } from "../types";
import { renderCategoryChart, renderSubjectChart } from "./BreakdownCharts";
import { openActivityDrawer, openSubjectDrawer } from "./ActivityDrawer";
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
  private subjectCategory = "";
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

        ${
          this.category
            ? `<button class="btn" id="clear-filters">Clear filters</button>`
            : ""
        }
      </div>

      <div class="card">
        <div class="card-header">
          <div class="card-title">Activity Timeline</div>
        </div>
        <div id="timeline-plot" class="plot-wrap"></div>
        <div id="timeline-legend" class="legend"></div>
      </div>

      <div class="two-col">
        <div class="card">
          <div class="card-header">
            <div class="card-title">Totals by Category</div>
          </div>
          <div id="category-chart" class="plot-wrap"></div>
        </div>
        <div class="card">
          <div class="card-header">
            <div class="card-title">Totals by Subject</div>
          </div>
          <div id="subject-chart" class="plot-wrap"></div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div class="card-title">Sleep &amp; Health</div>
          <div class="card-sub" id="sleep-sub"></div>
        </div>
        <div id="sleep-panel"></div>
      </div>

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

    this.root.querySelector("#clear-filters")?.addEventListener("click", () => {
      this.category = "";
      this.renderShell();
      void this.load();
    });
  }

  async load(): Promise<void> {
    const data = await fetchDashboard({
      start: this.startDay,
      end: this.endDay,
      category: this.category || undefined,
      subjectCategory: this.subjectCategory || undefined,
    });
    this.lastData = data;
    this.renderCharts();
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
        activities: this.lastData.activities,
        coverage: this.lastData.coverage,
        onSelectActivity: (id) => {
          void openActivityDrawer(id, () => void this.load(), { start: this.startDay, end: this.endDay });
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
      renderCategoryChart(catEl, this.lastData.category_totals, this.subjectCategory, (cat) => {
        this.subjectCategory = cat;
        void this.load();
      });
    }

    const subjectEl = this.root.querySelector("#subject-chart") as HTMLElement | null;
    if (subjectEl) {
      renderSubjectChart(subjectEl, this.lastData.subject_totals, (id) =>
        void openSubjectDrawer(id, { start: this.startDay, end: this.endDay }, () => void this.load())
      );
    }

    const sleepEl = this.root.querySelector("#sleep-panel") as HTMLElement | null;
    if (sleepEl) {
      const sub = renderSleepPanel(sleepEl, this.lastData.days, this.lastData.sleep_stages);
      const subEl = this.root.querySelector("#sleep-sub");
      if (subEl) subEl.textContent = sub;
    }
  }
}
