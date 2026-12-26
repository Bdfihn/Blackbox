import { fetchDashboard } from "../api";
import { addDays, CATEGORY_COLORS, formatRangeLabel } from "../format";
import type { DashboardResponse, HealthInfo } from "../types";
import { renderCategoryChart, renderSubjectChart } from "./BreakdownCharts";
import { openActivityDrawer, openSubjectDrawer } from "./ActivityDrawer";
import { renderSleepPanel } from "./SleepPanel";
import { CHEVRON_LEFT, CHEVRON_RIGHT, openRangePicker } from "./RangePicker";
import { renderTimelinePlot, rowDay } from "./TimelinePlot";

type Preset = "day" | "week" | "month" | "custom";

const PRESETS: Preset[] = ["day", "week", "month", "custom"];

export class DashboardView {
  private root: HTMLElement;
  private health: HealthInfo;
  private preset: Preset;
  private startDay: string;
  private endDay: string;
  private category = "";
  private subjectCategory = "";
  private tooltipEl: HTMLElement;
  private lastData: DashboardResponse | null = null;
  private requestId = 0;
  private growTimer = 0;
  private resizeObserver: ResizeObserver | null = null;

  constructor(root: HTMLElement, health: HealthInfo, tooltipEl: HTMLElement) {
    this.root = root;
    this.health = health;
    this.tooltipEl = tooltipEl;
    const saved = localStorage.getItem("dashboard-preset") as Preset;
    this.preset = PRESETS.includes(saved) ? saved : "day";
    const [start, end] = (localStorage.getItem("dashboard-custom") ?? "").split("/");
    if (this.preset === "custom" && start && end) {
      this.startDay = start;
      this.endDay = end;
    } else {
      if (this.preset === "custom") this.preset = "day";
      [this.startDay, this.endDay] = this.presetRange(health.today);
    }
    const [seenStart, seenEnd] = (sessionStorage.getItem("dashboard-range") ?? "").split("/");
    if (seenStart && seenEnd) {
      this.startDay = seenStart;
      this.endDay = seenEnd;
    }
  }

  private presetRange(anchor: string): [string, string] {
    const span = this.preset === "month" ? 30 : this.preset === "week" ? 7 : this.preset === "day" ? 1 : 0;
    return span ? [addDays(anchor, 1 - span), anchor] : [this.startDay, this.endDay];
  }

  async mount(): Promise<void> {
    this.renderShell();
    this.root.classList.add("entering");
    window.setTimeout(() => this.root.classList.remove("entering"), 900);
    this.watchWidth();
    await this.load();
  }

  private watchWidth(): void {
    this.resizeObserver?.disconnect();
    let width = this.root.clientWidth;
    let timer = 0;
    this.resizeObserver = new ResizeObserver(() => {
      if (Math.abs(this.root.clientWidth - width) < 8) return;
      width = this.root.clientWidth;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        if (this.root.querySelector("#timeline-plot")) this.renderCharts();
      }, 180);
    });
    this.resizeObserver.observe(this.root);
  }

  private updateControls(): void {
    this.root.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-preset") === this.preset);
    });
    const label = this.root.querySelector("#range-label");
    if (label) label.textContent = formatRangeLabel(this.startDay, this.endDay, Number(this.health.today.slice(0, 4)));
    const next = this.root.querySelector("#step-next") as HTMLButtonElement | null;
    if (next) next.disabled = this.endDay >= this.health.today;
    const today = this.root.querySelector("#jump-today") as HTMLButtonElement | null;
    if (today) today.disabled = this.endDay === this.health.today;
    const select = this.root.querySelector("#filter-category") as HTMLSelectElement | null;
    if (select) select.value = this.category;
  }

  private applyPreset(preset: Preset): void {
    this.preset = preset;
    localStorage.setItem("dashboard-preset", preset);
    [this.startDay, this.endDay] = this.presetRange(this.endDay);
    if (preset === "custom") localStorage.setItem("dashboard-custom", `${this.startDay}/${this.endDay}`);
    sessionStorage.setItem("dashboard-range", `${this.startDay}/${this.endDay}`);
    this.updateControls();
    void this.load();
  }

  showDayOf(localIso: string): void {
    const day = rowDay(localIso, this.health.day_boundary_hour);
    if (this.startDay === day && this.endDay === day) return;
    this.endDay = day;
    this.applyPreset("day");
  }

  private stepRange(direction: -1 | 1): void {
    const span =
      this.preset === "day" ? 1 : this.preset === "week" ? 7 : this.preset === "month" ? 30 : 7;
    this.setRange(addDays(this.startDay, direction * span), addDays(this.endDay, direction * span));
  }

  private jumpToToday(): void {
    const today = this.health.today;
    const days = (Date.parse(today) - Date.parse(this.endDay)) / 86_400_000;
    this.setRange(addDays(this.startDay, days), today);
  }

  private setRange(start: string, end: string): void {
    this.startDay = start;
    this.endDay = end;
    if (this.preset === "custom") localStorage.setItem("dashboard-custom", `${start}/${end}`);
    sessionStorage.setItem("dashboard-range", `${start}/${end}`);
    this.updateControls();
    void this.load();
  }

  private renderShell(): void {
    this.root.innerHTML = `
      <div class="controls-bar">
        <div class="btn-group">
          <button data-preset="day">Day</button>
          <button data-preset="week">Week</button>
          <button data-preset="month">Month</button>
          <button data-preset="custom">Custom</button>
        </div>

        <div class="range-nav">
          <button class="icon-btn" id="step-prev" aria-label="Earlier">${CHEVRON_LEFT}</button>
          <button class="range-label" id="range-label"></button>
          <button class="icon-btn" id="step-next" aria-label="Later">${CHEVRON_RIGHT}</button>
          <button class="icon-btn today-btn" id="jump-today">Today</button>
        </div>

        <select id="filter-category">
          <option value="">All categories</option>
          ${Object.keys(CATEGORY_COLORS)
            .filter((c) => c !== "uncategorized")
            .map((c) => `<option value="${c}">${c}</option>`)
            .join("")}
        </select>
      </div>

      <div id="gap-prompts"></div>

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

    this.updateControls();
    this.root.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.applyPreset(btn.getAttribute("data-preset") as Preset);
      });
    });

    this.root.querySelector("#step-prev")?.addEventListener("click", () => this.stepRange(-1));
    this.root.querySelector("#step-next")?.addEventListener("click", () => this.stepRange(1));
    this.root.querySelector("#jump-today")?.addEventListener("click", () => this.jumpToToday());

    const label = this.root.querySelector("#range-label") as HTMLElement;
    label.addEventListener("click", () =>
      openRangePicker(label, {
        mode: this.preset,
        start: this.startDay,
        end: this.endDay,
        today: this.health.today,
        onPick: (start, end) => this.setRange(start, end),
      })
    );

    this.root.querySelector("#filter-category")?.addEventListener("change", (ev) => {
      this.category = (ev.target as HTMLSelectElement).value;
      void this.load();
    });
  }

  async refresh(health: HealthInfo): Promise<void> {
    this.health = health;
    this.updateControls();
    await this.load(false);
  }

  async load(animate = true): Promise<void> {
    const id = ++this.requestId;
    const data = await fetchDashboard({
      start: this.startDay,
      end: this.endDay,
      category: this.category || undefined,
      subjectCategory: this.subjectCategory || undefined,
    });
    if (id !== this.requestId) return;
    this.lastData = data;
    if (!animate) {
      const scroll = window.scrollY;
      this.tooltipEl.style.display = "none";
      this.renderCharts();
      window.scrollTo({ top: scroll, behavior: "instant" });
      return;
    }
    window.clearTimeout(this.growTimer);
    this.root.classList.add("grow");
    this.renderCharts();
    this.growTimer = window.setTimeout(() => this.root.classList.remove("grow"), 700);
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
        photos: this.lastData.photos,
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
        `<span class="legend-item"><span class="legend-dot" style="background:#e6e8ec;border-radius:50%"></span>photo</span>` +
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
          this.updateControls();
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
