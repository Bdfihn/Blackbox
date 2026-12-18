import * as Plot from "@observablehq/plot";
import {
  CATEGORY_COLORS,
  formatDuration,
  formatOffsetTick,
  listDaysBetween,
  toHourOffset,
} from "../format";
import type { CoverageRow, SegmentRow } from "../types";

interface TimelineItem {
  id: number;
  day: string;
  x1: number;
  x2: number;
  category: string;
  entity: string;
  label: string;
  startLocal: string;
  endLocal: string;
  durationSecs: number;
  focusedSecs: number;
  secondaryRaw: string;
}

interface UncoveredBand {
  day: string;
  x1: number;
  x2: number;
}

function computeUncoveredBands(
  days: string[],
  coverage: CoverageRow[],
  boundaryHour: number,
  today: string
): UncoveredBand[] {
  const byDay = new Map<string, Array<[number, number]>>();
  for (const cov of coverage) {
    if (cov.source !== "activitywatch") continue;
    const x1 = Math.max(0, toHourOffset(cov.start_local, boundaryHour));
    let x2 = toHourOffset(cov.end_local, boundaryHour);
    if (x2 <= x1 && cov.covered_secs > 0) x2 = Math.min(24, x1 + cov.covered_secs / 3600);
    x2 = Math.min(24, x2);
    if (x2 <= x1) continue;
    const list = byDay.get(cov.logical_day) ?? [];
    list.push([x1, x2]);
    byDay.set(cov.logical_day, list);
  }

  const now = new Date();
  const nowOffset = (() => {
    let h = now.getHours() + now.getMinutes() / 60 - boundaryHour;
    if (h < 0) h += 24;
    return Math.min(24, Math.max(0, h));
  })();

  const bands: UncoveredBand[] = [];
  for (const day of days) {
    if (day > today) continue;
    const maxHour = day === today ? nowOffset : 24;
    const raw = (byDay.get(day) ?? []).sort((a, b) => a[0] - b[0]);
    const merged: Array<[number, number]> = [];
    for (const [s, e] of raw) {
      if (merged.length && s <= merged[merged.length - 1][1] + 0.05) {
        merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], e);
      } else {
        merged.push([s, e]);
      }
    }
    let cursor = 0;
    for (const [s, e] of merged) {
      if (s > cursor + 0.05) {
        bands.push({ day, x1: cursor, x2: Math.min(maxHour, s) });
      }
      cursor = Math.max(cursor, e);
    }
    if (cursor < maxHour - 0.05) {
      bands.push({ day, x1: cursor, x2: maxHour });
    }
  }
  return bands;
}

export function renderTimelinePlot(
  container: HTMLElement,
  opts: {
    startDay: string;
    endDay: string;
    today: string;
    boundaryHour: number;
    segments: SegmentRow[];
    coverage: CoverageRow[];
    zoomDomain: [number, number];
    onZoomChange: (next: [number, number]) => void;
    onSelectSegment: (id: number) => void;
    tooltipEl: HTMLElement;
  }
): void {
  container.innerHTML = "";
  const days = listDaysBetween(opts.startDay, opts.endDay);
  const [z0, z1] = opts.zoomDomain;

  const items: TimelineItem[] = [];
  for (const s of opts.segments) {
    const x1 = toHourOffset(s.start_local, opts.boundaryHour);
    const x2 = Math.min(24, x1 + Math.max(0.05, s.duration_secs / 3600));
    if (x2 < z0 || x1 > z1) continue;
    items.push({
      id: s.id,
      day: s.logical_day,
      x1: Math.max(z0, x1),
      x2: Math.min(z1, x2),
      category: s.primary_category,
      entity: s.primary_entity,
      label: s.label,
      startLocal: s.start_local,
      endLocal: s.end_local,
      durationSecs: s.duration_secs,
      focusedSecs: s.focused_secs,
      secondaryRaw: s.secondary_entities,
    });
  }

  const uncovered = computeUncoveredBands(days, opts.coverage, opts.boundaryHour, opts.today)
    .filter((b) => b.x2 > z0 && b.x1 < z1)
    .map((b) => ({ ...b, x1: Math.max(z0, b.x1), x2: Math.min(z1, b.x2) }));

  const width = Math.max(700, container.clientWidth || 960);
  const height = Math.max(110, days.length * 36 + 50);

  const plot = Plot.plot({
    width,
    height,
    marginLeft: 88,
    marginRight: 16,
    marginTop: 10,
    marginBottom: 32,
    x: {
      domain: [z0, z1],
      label: null,
      grid: true,
      tickFormat: (d) => formatOffsetTick(Number(d), opts.boundaryHour),
    },
    y: {
      domain: days,
      label: null,
      padding: 0.22,
    },
    color: {
      domain: Object.keys(CATEGORY_COLORS),
      range: Object.values(CATEGORY_COLORS),
    },
    marks: [
      Plot.barX(uncovered, {
        x1: "x1",
        x2: "x2",
        y: "day",
        fill: "#1a1d24",
        stroke: "#2b303c",
        strokeDasharray: "2,2",
        rx: 3,
      }),
      Plot.barX(items, {
        x1: "x1",
        x2: "x2",
        y: "day",
        fill: "category",
        rx: 3,
        insetTop: 1,
        insetBottom: 1,
      }),
      Plot.ruleX([z0]),
    ],
  });

  const barRects = plot.querySelectorAll('g[aria-label="bar"] rect');
  const uncoveredCount = uncovered.length;
  barRects.forEach((rect, idx) => {
    const el = rect as SVGRectElement;
    if (idx < uncoveredCount) {
      const band = uncovered[idx];
      el.style.cursor = "default";
      el.addEventListener("mousemove", (ev) => {
        opts.tooltipEl.style.display = "block";
        opts.tooltipEl.style.left = `${ev.clientX + 12}px`;
        opts.tooltipEl.style.top = `${ev.clientY + 12}px`;
        opts.tooltipEl.innerHTML =
          `<strong>No data</strong><br>` +
          `${band.day} · ${formatOffsetTick(band.x1, opts.boundaryHour)}–${formatOffsetTick(band.x2, opts.boundaryHour)}`;
      });
      el.addEventListener("mouseleave", () => {
        opts.tooltipEl.style.display = "none";
      });
      return;
    }

    const item = items[idx - uncoveredCount];
    if (!item) return;
    el.style.cursor = "pointer";
    el.addEventListener("mousemove", (ev) => {
      opts.tooltipEl.style.display = "block";
      opts.tooltipEl.style.left = `${ev.clientX + 12}px`;
      opts.tooltipEl.style.top = `${ev.clientY + 12}px`;
      const tStart = item.startLocal.slice(11, 16);
      const tEnd = item.endLocal.slice(11, 16);
      opts.tooltipEl.innerHTML =
        `<strong>${escapeHtml(item.entity)}</strong> <span style="color:#8b92a1">(${escapeHtml(item.category)})</span><br>` +
        `<div>${tStart}–${tEnd} · ${formatDuration(item.focusedSecs)}</div>` +
        `<div style="color:#cbd5e1;margin-top:3px">${escapeHtml(item.label)}</div>`;
    });
    el.addEventListener("mouseleave", () => {
      opts.tooltipEl.style.display = "none";
    });
    el.addEventListener("click", () => {
      opts.tooltipEl.style.display = "none";
      opts.onSelectSegment(item.id);
    });
  });

  plot.addEventListener(
    "wheel",
    (e) => {
      const ev = e as WheelEvent;
      if (!ev.ctrlKey && !ev.shiftKey && Math.abs(ev.deltaY) < 4) return;
      ev.preventDefault();
      const span = z1 - z0;
      const factor = ev.deltaY > 0 ? 1.25 : 0.8;
      const nextSpan = Math.min(24, Math.max(2, span * factor));
      const rect = plot.getBoundingClientRect();
      const ratio = Math.min(1, Math.max(0, (ev.clientX - rect.left - 88) / Math.max(1, rect.width - 104)));
      const anchor = z0 + span * ratio;
      let next0 = anchor - nextSpan * ratio;
      let next1 = next0 + nextSpan;
      if (next0 < 0) {
        next0 = 0;
        next1 = nextSpan;
      }
      if (next1 > 24) {
        next1 = 24;
        next0 = Math.max(0, 24 - nextSpan);
      }
      opts.onZoomChange([Number(next0.toFixed(2)), Number(next1.toFixed(2))]);
    },
    { passive: false }
  );

  container.appendChild(plot);
}

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
