import { addDays, CATEGORY_COLORS } from "./format";

export type Preset = "day" | "week" | "month" | "custom";

const SPAN: Record<Preset, number> = { day: 1, week: 7, month: 30, custom: 7 };

export class RangeState {
  preset: Preset = "week";
  start: string;
  end: string;
  category = "";
  private listeners = new Set<() => void>();

  constructor(today: string) {
    this.end = today;
    this.start = addDays(today, -6);
  }

  onChange(fn: () => void): void {
    this.listeners.add(fn);
  }

  private emit(): void {
    this.listeners.forEach((fn) => fn());
  }

  setPreset(preset: Preset): void {
    this.preset = preset;
    if (preset !== "custom") this.start = addDays(this.end, -(SPAN[preset] - 1));
    this.emit();
  }

  setDates(start: string, end: string): void {
    this.preset = "custom";
    this.start = start;
    this.end = end;
    this.emit();
  }

  step(direction: -1 | 1): void {
    const span = this.preset === "custom" ? SPAN.custom : SPAN[this.preset];
    this.start = addDays(this.start, direction * span);
    this.end = addDays(this.end, direction * span);
    this.emit();
  }

  setCategory(category: string): void {
    this.category = category;
    this.emit();
  }
}

export function renderRangeBar(container: HTMLElement, range: RangeState, opts: { category?: boolean } = {}): void {
  const presets: Preset[] = ["day", "week", "month", "custom"];
  container.innerHTML = `
    <div class="controls-bar">
      <div class="btn-group">
        ${presets
          .map((p) => `<button data-preset="${p}" class="${range.preset === p ? "active" : ""}">${p[0].toUpperCase()}${p.slice(1)}</button>`)
          .join("")}
      </div>
      <button class="btn" data-step="-1">&lt;</button>
      <input type="date" data-date="start" value="${range.start}">
      <span class="muted">to</span>
      <input type="date" data-date="end" value="${range.end}">
      <button class="btn" data-step="1">&gt;</button>
      ${
        opts.category
          ? `<select data-category>
              <option value="">All categories</option>
              ${Object.keys(CATEGORY_COLORS)
                .filter((c) => c !== "uncategorized")
                .map((c) => `<option value="${c}" ${range.category === c ? "selected" : ""}>${c}</option>`)
                .join("")}
            </select>`
          : ""
      }
    </div>
  `;
  container.querySelectorAll<HTMLElement>("[data-preset]").forEach((btn) =>
    btn.addEventListener("click", () => range.setPreset(btn.dataset.preset as Preset))
  );
  container.querySelectorAll<HTMLElement>("[data-step]").forEach((btn) =>
    btn.addEventListener("click", () => range.step(Number(btn.dataset.step) as -1 | 1))
  );
  const startInput = container.querySelector<HTMLInputElement>('[data-date="start"]')!;
  const endInput = container.querySelector<HTMLInputElement>('[data-date="end"]')!;
  const onDate = () => {
    if (startInput.value && endInput.value && startInput.value <= endInput.value) {
      range.setDates(startInput.value, endInput.value);
    }
  };
  startInput.addEventListener("change", onDate);
  endInput.addEventListener("change", onDate);
  container
    .querySelector<HTMLSelectElement>("[data-category]")
    ?.addEventListener("change", (ev) => range.setCategory((ev.target as HTMLSelectElement).value));
}
