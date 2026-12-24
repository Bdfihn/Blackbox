import * as Plot from "@observablehq/plot";
import {
  addDays,
  CATEGORY_COLORS,
  formatClock,
  formatDayLabel,
  formatDuration,
  formatOffsetTick,
  listDaysBetween,
  toHourOffset,
} from "../format";
import { openPhoto, photoSrc } from "./PhotoViewer";
import type { CoverageRow, ActivityRow, PhotoRef } from "../types";

interface TimelineItem {
  id: number;
  day: string;
  x1: number;
  x2: number;
  category: string;
  subject: string;
  title: string;
  startLocal: string;
  endLocal: string;
  durationSecs: number;
  focusedSecs: number;
  sideRaw: string;
}

interface PhotoMark {
  id: string;
  day: string;
  x: number;
  timeLocal: string;
  place: string;
}

export function rowDay(localIso: string, boundaryHour: number): string {
  const date = localIso.slice(0, 10);
  return Number(localIso.slice(11, 13)) < boundaryHour ? addDays(date, -1) : date;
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
    activities: ActivityRow[];
    coverage: CoverageRow[];
    photos: PhotoRef[];
    onSelectActivity: (id: number) => void;
    tooltipEl: HTMLElement;
  }
): void {
  container.innerHTML = "";
  const days = listDaysBetween(opts.startDay, opts.endDay);

  const shown = new Set(days);
  const items: TimelineItem[] = [];
  for (const s of opts.activities) {
    const start = toHourOffset(s.start_local, opts.boundaryHour);
    const end = start + Math.max(0.05, s.duration_secs / 3600);
    const firstRow = rowDay(s.start_local, opts.boundaryHour);
    for (let row = 0; row * 24 < end; row++) {
      const day = addDays(firstRow, row);
      if (!shown.has(day)) continue;
      items.push({
        id: s.id,
        day,
        x1: Math.max(0, start - row * 24),
        x2: Math.min(24, end - row * 24),
        category: s.category,
        subject: s.main_subject,
        title: s.title,
        startLocal: s.start_local,
        endLocal: s.end_local,
        durationSecs: s.duration_secs,
        focusedSecs: s.focused_secs,
        sideRaw: s.side_subjects,
      });
    }
  }

  const photos: PhotoMark[] = opts.photos
    .map((p) => ({
      id: p.id,
      day: rowDay(p.time_local, opts.boundaryHour),
      x: toHourOffset(p.time_local, opts.boundaryHour),
      timeLocal: p.time_local,
      place: p.place,
    }))
    .filter((p) => shown.has(p.day));

  const uncovered = computeUncoveredBands(days, opts.coverage, opts.boundaryHour, opts.today);

  const width = Math.max(700, container.clientWidth || 960);
  const height = Math.max(110, days.length * 36 + 50);
  const bandwidth = ((height - 42) / (days.length + 0.22)) * 0.78;

  const plot = Plot.plot({
    width,
    height,
    marginLeft: 88,
    marginRight: 16,
    marginTop: 10,
    marginBottom: 32,
    x: {
      domain: [0, 24],
      label: null,
      grid: true,
      tickFormat: (d) => formatOffsetTick(Number(d), opts.boundaryHour),
    },
    y: {
      domain: days,
      label: null,
      tickFormat: formatDayLabel,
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
      Plot.ruleX([0]),
      Plot.dot(photos, {
        x: "x",
        y: "day",
        dy: bandwidth / 2 - 1,
        r: 2.5,
        fill: "#e6e8ec",
        stroke: "#14161b",
        strokeWidth: 1,
      }),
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
      const tStart = formatClock(item.startLocal);
      const tEnd = formatClock(item.endLocal);
      opts.tooltipEl.innerHTML =
        `<strong>${escapeHtml(item.subject)}</strong> <span style="color:#8b92a1">(${escapeHtml(item.category)})</span><br>` +
        `<div>${tStart}–${tEnd} · ${formatDuration(item.focusedSecs)}</div>` +
        `<div style="color:#cbd5e1;margin-top:3px">${escapeHtml(item.title)}</div>`;
    });
    el.addEventListener("mouseleave", () => {
      opts.tooltipEl.style.display = "none";
    });
    el.addEventListener("click", () => {
      opts.tooltipEl.style.display = "none";
      opts.onSelectActivity(item.id);
    });
  });

  plot.querySelectorAll('g[aria-label="dot"] circle').forEach((circle, idx) => {
    const photo = photos[idx];
    if (!photo) return;
    const el = circle as SVGCircleElement;
    const src = photoSrc(photo.id);
    el.style.cursor = "pointer";
    el.addEventListener("mousemove", (ev) => {
      opts.tooltipEl.style.display = "block";
      opts.tooltipEl.style.left = `${ev.clientX + 12}px`;
      opts.tooltipEl.style.top = `${ev.clientY + 12}px`;
      opts.tooltipEl.innerHTML =
        `<img class="tooltip-photo" src="${src}" alt="">` +
        `<div>${formatClock(photo.timeLocal)}${photo.place ? ` · ${escapeHtml(photo.place)}` : ""}</div>`;
    });
    el.addEventListener("mouseleave", () => {
      opts.tooltipEl.style.display = "none";
    });
    el.addEventListener("click", () => {
      opts.tooltipEl.style.display = "none";
      openPhoto(photo.id);
    });
  });

  container.appendChild(plot);
}

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
