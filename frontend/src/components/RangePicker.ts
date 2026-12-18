import { addDays } from "../format";

export type PickMode = "day" | "week" | "month" | "custom";

const SPAN: Record<Exclude<PickMode, "custom">, number> = { day: 1, week: 7, month: 30 };
const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
export const CHEVRON_LEFT = `<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M10 3.5L5.5 8l4.5 4.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
export const CHEVRON_RIGHT = `<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M6 3.5L10.5 8 6 12.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`;

export function openRangePicker(
  anchor: HTMLElement,
  opts: { mode: PickMode; start: string; end: string; today: string; onPick: (start: string, end: string) => void }
): void {
  document.querySelector(".range-popover")?.remove();
  const pop = document.createElement("div");
  pop.className = "range-popover";
  document.body.appendChild(pop);
  const rect = anchor.getBoundingClientRect();
  pop.style.top = `${rect.bottom + window.scrollY + 6}px`;
  pop.style.left = `${rect.left + window.scrollX}px`;

  let [viewY, viewM] = opts.end.split("-").map(Number);
  let pending: string | null = null;
  let hover: string | null = null;

  const rangeFor = (day: string): [string, string] => {
    if (opts.mode === "custom") {
      if (!pending) return [day, day];
      return pending <= day ? [pending, day] : [day, pending];
    }
    return [addDays(day, 1 - SPAN[opts.mode]), day];
  };

  const close = () => {
    pop.remove();
    document.removeEventListener("mousedown", onOutside);
    document.removeEventListener("keydown", onKey);
  };
  const onOutside = (ev: MouseEvent) => {
    if (!pop.contains(ev.target as Node) && !anchor.contains(ev.target as Node)) close();
  };
  const onKey = (ev: KeyboardEvent) => {
    if (ev.key === "Escape") close();
  };

  const render = () => {
    const first = `${viewY}-${String(viewM).padStart(2, "0")}-01`;
    const lead = new Date(Date.UTC(viewY, viewM - 1, 1)).getUTCDay();
    const gridStart = addDays(first, -lead);
    const [selStart, selEnd] = hover ? rangeFor(hover) : pending ? [pending, pending] : [opts.start, opts.end];
    const cells: string[] = [];
    for (let i = 0; i < 42; i++) {
      const day = addDays(gridStart, i);
      const inMonth = Number(day.slice(5, 7)) === viewM;
      const future = day > opts.today;
      const cls = [
        "cal-day",
        inMonth ? "" : "outside",
        future ? "future" : "",
        day >= selStart && day <= selEnd ? "in-range" : "",
        day === selStart ? "range-start" : "",
        day === selEnd ? "range-end" : "",
        day === opts.today ? "today" : "",
      ]
        .filter(Boolean)
        .join(" ");
      cells.push(`<button type="button" class="${cls}" data-day="${day}" ${future ? "disabled" : ""}>${Number(day.slice(8))}</button>`);
    }
    const atLatest = `${viewY}-${String(viewM).padStart(2, "0")}` >= opts.today.slice(0, 7);
    pop.innerHTML = `
      <div class="cal-head">
        <button type="button" class="icon-btn" data-nav="-1" aria-label="Previous month">${CHEVRON_LEFT}</button>
        <span>${MONTH_NAMES[viewM - 1]} ${viewY}</span>
        <button type="button" class="icon-btn" data-nav="1" aria-label="Next month" ${atLatest ? "disabled" : ""}>${CHEVRON_RIGHT}</button>
      </div>
      <div class="cal-grid">
        ${["S", "M", "T", "W", "T", "F", "S"].map((d) => `<span class="cal-dow">${d}</span>`).join("")}
        ${cells.join("")}
      </div>
    `;
    pop.querySelectorAll<HTMLElement>("[data-nav]").forEach((btn) =>
      btn.addEventListener("click", () => {
        viewM += Number(btn.dataset.nav);
        if (viewM < 1) [viewY, viewM] = [viewY - 1, 12];
        if (viewM > 12) [viewY, viewM] = [viewY + 1, 1];
        render();
      })
    );
    pop.querySelectorAll<HTMLButtonElement>("[data-day]").forEach((cell) => {
      cell.addEventListener("mouseenter", () => {
        hover = cell.dataset.day ?? null;
        paint();
      });
      cell.addEventListener("click", () => {
        const day = cell.dataset.day as string;
        if (opts.mode === "custom" && !pending) {
          pending = day;
          hover = null;
          render();
          return;
        }
        const [s, e] = rangeFor(day);
        close();
        opts.onPick(s, e);
      });
    });
    pop.querySelector(".cal-grid")?.addEventListener("mouseleave", () => {
      hover = null;
      paint();
    });
  };

  const paint = () => {
    const [selStart, selEnd] = hover ? rangeFor(hover) : pending ? [pending, pending] : [opts.start, opts.end];
    pop.querySelectorAll<HTMLElement>("[data-day]").forEach((cell) => {
      const day = cell.dataset.day as string;
      cell.classList.toggle("in-range", day >= selStart && day <= selEnd);
      cell.classList.toggle("range-start", day === selStart);
      cell.classList.toggle("range-end", day === selEnd);
    });
  };

  render();
  document.addEventListener("mousedown", onOutside);
  document.addEventListener("keydown", onKey);
}
