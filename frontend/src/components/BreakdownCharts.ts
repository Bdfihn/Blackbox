import * as Plot from "@observablehq/plot";
import { CATEGORY_COLORS, formatDuration } from "../format";
import type { CategoryTotal, SubjectTotal } from "../types";

const TICK_GAP = 14;

interface LabelFit {
  margin: number;
  format: (label: string) => string;
}

function fitLabels(container: HTMLElement, labels: string[], width: number): LabelFit {
  const ctx = document.createElement("canvas").getContext("2d");
  if (!ctx) return { margin: 140, format: (s) => s };
  ctx.font = `11px ${getComputedStyle(container).fontFamily}`;
  const widest = Math.max(0, ...labels.map((l) => ctx.measureText(l).width));
  const margin = Math.min(Math.round(width * 0.4), Math.ceil(widest) + TICK_GAP);
  const room = margin - TICK_GAP;
  const format = (label: string) => {
    if (ctx.measureText(label).width <= room) return label;
    let cut = label;
    while (cut.length > 1 && ctx.measureText(`${cut}…`).width > room) cut = cut.slice(0, -1);
    return `${cut.trimEnd()}…`;
  };
  return { margin, format };
}

function hoursBarChart<T extends { key: string; category: string; hours: number; label: string }>(
  container: HTMLElement,
  data: T[],
  rowHeight: number,
  fillOpacity?: (d: T) => number
): SVGSVGElement | HTMLElement {
  const width = Math.max(320, container.clientWidth || 440);
  const fit = fitLabels(container, data.map((d) => d.key), width);
  return Plot.plot({
    width,
    height: Math.max(120, data.length * rowHeight + 30),
    marginLeft: fit.margin,
    marginRight: 52,
    marginTop: 6,
    marginBottom: 24,
    style: { fontSize: "11px" },
    x: { label: "Hours", labelArrow: "none", grid: true },
    y: { label: null, domain: data.map((d) => d.key), tickFormat: fit.format },
    color: {
      domain: Object.keys(CATEGORY_COLORS),
      range: Object.values(CATEGORY_COLORS),
    },
    marks: [
      Plot.barX(data, {
        x: "hours",
        y: "key",
        fill: "category",
        fillOpacity: fillOpacity ?? 1,
        rx: 3,
        title: (d: T) => `${d.key}\n${d.label}`,
      }),
      Plot.text(data, {
        x: "hours",
        y: "key",
        text: "label",
        dx: 6,
        textAnchor: "start",
        fill: "#cbd5e1",
      }),
    ],
  });
}

export function renderCategoryChart(
  container: HTMLElement,
  totals: CategoryTotal[],
  selectedCategory: string,
  onSelectCategory: (cat: string) => void
): void {
  container.innerHTML = "";
  if (!totals.length) {
    container.innerHTML = `<div class="empty-msg">No category activity in this range.</div>`;
    return;
  }

  const data = totals.map((t) => ({
    key: t.category,
    category: t.category,
    hours: Number((t.total_secs / 3600).toFixed(2)),
    label: formatDuration(t.total_secs),
  }));

  const plot = hoursBarChart(container, data, 28, (d) =>
    !selectedCategory || d.category === selectedCategory ? 1 : 0.3
  );

  plot.querySelectorAll('g[aria-label="bar"] rect').forEach((rect, idx) => {
    const item = data[idx];
    if (!item) return;
    (rect as SVGRectElement).style.cursor = "pointer";
    rect.addEventListener("click", () => {
      onSelectCategory(selectedCategory === item.category ? "" : item.category);
    });
  });

  container.appendChild(plot);
}

export function renderSubjectChart(
  container: HTMLElement,
  totals: SubjectTotal[],
  onSelectSubject: (id: number) => void
): void {
  container.innerHTML = "";
  const top = totals.slice(0, 12);
  if (!top.length) {
    container.innerHTML = `<div class="empty-msg">No tracked time in this range.</div>`;
    return;
  }

  const data = top.map((t) => ({
    key: t.subject,
    category: t.category,
    hours: Number((t.total_secs / 3600).toFixed(2)),
    label: formatDuration(t.total_secs),
  }));

  const plot = hoursBarChart(container, data, 26);
  plot.querySelectorAll('g[aria-label="bar"] rect').forEach((rect, idx) => {
    const id = top[idx]?.subject_id;
    if (id == null) return;
    (rect as SVGRectElement).style.cursor = "pointer";
    rect.addEventListener("click", () => onSelectSubject(id));
  });
  plot.querySelectorAll('g[aria-label="y-axis tick label"] text').forEach((label, idx) => {
    const id = top[idx]?.subject_id;
    if (id == null) return;
    (label as SVGTextElement).style.cursor = "pointer";
    label.addEventListener("click", () => onSelectSubject(id));
  });
  container.appendChild(plot);
}
