import * as Plot from "@observablehq/plot";
import { CATEGORY_COLORS, formatDuration } from "../format";
import type { CategoryTotal, EntityTotal } from "../types";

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
    category: t.category,
    hours: Number((t.total_secs / 3600).toFixed(2)),
    label: formatDuration(t.total_secs),
  }));

  const plot = Plot.plot({
    width: Math.max(320, container.clientWidth || 440),
    height: Math.max(120, data.length * 28 + 30),
    marginLeft: 100,
    marginRight: 52,
    marginTop: 6,
    marginBottom: 24,
    x: { label: "Hours", grid: true },
    y: { label: null, domain: data.map((d) => d.category) },
    color: {
      domain: Object.keys(CATEGORY_COLORS),
      range: Object.values(CATEGORY_COLORS),
    },
    marks: [
      Plot.barX(data, {
        x: "hours",
        y: "category",
        fill: "category",
        fillOpacity: (d) => (!selectedCategory || d.category === selectedCategory ? 1 : 0.3),
        rx: 3,
      }),
      Plot.text(data, {
        x: "hours",
        y: "category",
        text: "label",
        dx: 6,
        textAnchor: "start",
        fill: "#cbd5e1",
        fontSize: 11,
      }),
    ],
  });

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

export function renderEntityChart(
  container: HTMLElement,
  totals: EntityTotal[],
  selectedEntityId: number | null,
  onSelectEntity: (entityId: number | null) => void
): void {
  container.innerHTML = "";
  const top = totals.slice(0, 12);
  if (!top.length) {
    container.innerHTML = `<div class="empty-msg">No entity activity in this range.</div>`;
    return;
  }

  const data = top.map((t) => ({
    entityId: t.entity_id,
    name: t.entity_name,
    category: t.category,
    hours: Number((t.total_secs / 3600).toFixed(2)),
    label: formatDuration(t.total_secs),
  }));

  const plot = Plot.plot({
    width: Math.max(320, container.clientWidth || 440),
    height: Math.max(120, data.length * 26 + 30),
    marginLeft: 130,
    marginRight: 52,
    marginTop: 6,
    marginBottom: 24,
    x: { label: "Hours", grid: true },
    y: { label: null, domain: data.map((d) => d.name) },
    color: {
      domain: Object.keys(CATEGORY_COLORS),
      range: Object.values(CATEGORY_COLORS),
    },
    marks: [
      Plot.barX(data, {
        x: "hours",
        y: "name",
        fill: "category",
        fillOpacity: (d) => (selectedEntityId == null || d.entityId === selectedEntityId ? 1 : 0.3),
        rx: 3,
      }),
      Plot.text(data, {
        x: "hours",
        y: "name",
        text: "label",
        dx: 6,
        textAnchor: "start",
        fill: "#cbd5e1",
        fontSize: 11,
      }),
    ],
  });

  plot.querySelectorAll('g[aria-label="bar"] rect').forEach((rect, idx) => {
    const item = data[idx];
    if (!item || item.entityId == null) return;
    (rect as SVGRectElement).style.cursor = "pointer";
    rect.addEventListener("click", () => {
      onSelectEntity(selectedEntityId === item.entityId ? null : item.entityId);
    });
  });

  container.appendChild(plot);
}
