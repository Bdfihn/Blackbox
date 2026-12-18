import * as Plot from "@observablehq/plot";
import { escapeHtml, formatDuration } from "../format";
import type { AskStreamEvent } from "../types";

const isSeconds = (label: string) => /secs|seconds/i.test(label);
const isIsoDate = (v: unknown) => typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v);
const axisLabel = (col: string) => (isSeconds(col) ? "hours" : col);

function formatCell(col: string, cell: unknown): string {
  if (cell == null) return "—";
  if (isSeconds(col) && typeof cell === "number") return formatDuration(cell);
  return String(cell);
}

export function renderToolResultBlock(container: HTMLElement, event: AskStreamEvent): void {
  const res = event.result;
  if (!res) return;

  const card = document.createElement("div");
  card.className = "tool-card";

  const statusTag = res.ok
    ? `<span style="color:#22c55e;font-size:11px">ok · ${res.row_count ?? 0} rows</span>`
    : `<span style="color:#ef4444;font-size:11px">error</span>`;

  card.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center">
      <strong style="font-size:12px">${escapeHtml(event.name ?? "tool")}</strong>
      ${statusTag}
    </div>
  `;

  if (!res.ok) {
    const err = document.createElement("pre");
    err.textContent = `${res.sql ? res.sql + "\n\n" : ""}${res.error ?? "Unknown error"}`;
    card.appendChild(err);
    container.appendChild(card);
    return;
  }

  if (event.name === "correlate" && res.stats && res.points) {
    const statsBar = document.createElement("div");
    statsBar.style.cssText = "font-size:12px;color:#cbd5e1;margin:8px 0;display:flex;flex-wrap:wrap;gap:14px";
    statsBar.innerHTML = `
      <span><strong>n</strong> = ${res.stats.n}</span>
      <span><strong>r</strong> = ${res.stats.pearson_r ?? "—"} (p = ${res.stats.pearson_p ?? "—"})</span>
      <span><strong>rho</strong> = ${res.stats.spearman_rho ?? "—"} (p = ${res.stats.spearman_p ?? "—"})</span>
      <span><strong>verdict:</strong> ${escapeHtml(res.stats.verdict)}</span>
    `;
    card.appendChild(statsBar);

    if (res.points.length >= 2) {
      const plotWrap = document.createElement("div");
      plotWrap.className = "plot-wrap";
      const scaleA = isSeconds(res.series_a_sql ?? "") ? 3600 : 1;
      const scaleB = isSeconds(res.series_b_sql ?? "") ? 3600 : 1;
      const points = res.points.map((p) => ({ day: p.day, a: p.a / scaleA, b: p.b / scaleB }));
      const label = (text: string | undefined, fallback: string, scale: number) =>
        `${text ?? fallback}${scale === 3600 ? " (hours)" : ""}`;
      const show = (v: number, scale: number) => (scale === 3600 ? formatDuration(v * 3600) : String(Math.round(v * 100) / 100));
      const slope = res.stats.slope;
      const intercept = res.stats.intercept;
      const trendMarks =
        slope != null && intercept != null
          ? (() => {
              const xs = res.points.map((p) => p.a);
              const ends = [Math.min(...xs), Math.max(...xs)];
              const linePts = ends.map((x) => ({ a: x / scaleA, b: (slope * x + intercept) / scaleB }));
              return [Plot.line(linePts, { x: "a", y: "b", stroke: "#f97316", strokeDasharray: "4,4" })];
            })()
          : [];
      const plot = Plot.plot({
        width: Math.max(420, container.clientWidth ? container.clientWidth - 40 : 720),
        height: 260,
        marginLeft: 56,
        marginBottom: 38,
        x: { label: label(res.chart?.x_label, "Series A", scaleA), grid: true },
        y: { label: label(res.chart?.y_label, "Series B", scaleB), grid: true },
        marks: [
          Plot.dot(points, {
            x: "a",
            y: "b",
            fill: "#3b82f6",
            r: 4,
            tip: true,
            title: (d) => `${d.day}\n${show(d.a, scaleA)} · ${show(d.b, scaleB)}`,
          }),
          ...trendMarks,
        ],
      });
      plotWrap.appendChild(plot);
      card.appendChild(plotWrap);
    }

    const details = document.createElement("details");
    details.style.marginTop = "8px";
    details.innerHTML = `<summary style="font-size:11px;color:#8b92a1;cursor:pointer">SQL queries (lag ${event.args?.lag ?? 0}d)</summary>`;
    const pre = document.createElement("pre");
    pre.textContent = `Series A:\n${res.series_a_sql}\n\nSeries B:\n${res.series_b_sql}`;
    details.appendChild(pre);
    card.appendChild(details);
    container.appendChild(card);
    return;
  }

  if (event.name === "run_sql" && res.columns && res.rows) {
    const cols = res.columns;
    const spec = res.chart;
    let charted = false;
    if (spec && spec.x && spec.y && res.rows.length >= 2) {
      const { x, y } = spec;
      const dated = spec.type !== "hbar" && res.rows.every((r) => isIsoDate(r[cols.indexOf(x)]));
      const objects = res.rows.map((r) => {
        const obj: Record<string, unknown> = {};
        cols.forEach((c, i) => {
          const v = r[i];
          obj[c] = isSeconds(c) && typeof v === "number" ? v / 3600 : dated && typeof v === "string" && isIsoDate(v) ? new Date(v) : v;
        });
        return obj;
      });
      const width = Math.max(420, container.clientWidth ? container.clientWidth - 40 : 720);
      let plot: SVGSVGElement | HTMLElement;
      if (spec.type === "hbar") {
        const top = objects.slice(0, 20);
        plot = Plot.plot({
          width,
          height: Math.max(140, top.length * 26 + 34),
          marginLeft: 140,
          marginBottom: 32,
          x: { label: axisLabel(x), grid: true },
          y: { label: null, domain: top.map((o) => String(o[y] ?? "")) },
          marks: [Plot.barX(top, { x, y, fill: "#3b82f6", tip: true, rx: 3 })],
        });
      } else if (dated) {
        plot = Plot.plot({
          width,
          height: 240,
          marginLeft: 56,
          marginBottom: 30,
          x: { type: "utc", label: null },
          y: { label: axisLabel(y), grid: true },
          marks:
            spec.type === "line"
              ? [
                  Plot.lineY(objects, { x, y, stroke: "#3b82f6", strokeWidth: 2 }),
                  Plot.dot(objects, { x, y, fill: "#3b82f6", r: 2.5, tip: true }),
                ]
              : [Plot.rectY(objects, { x, y, interval: "day", fill: "#3b82f6", inset: 2, tip: true })],
        });
      } else {
        plot = Plot.plot({
          width,
          height: 240,
          marginLeft: 56,
          marginBottom: 36,
          x: { type: "band", label: null },
          y: { label: axisLabel(y), grid: true },
          marks: [Plot.barY(objects, { x, y, fill: "#3b82f6", tip: true, rx: 3 })],
        });
      }
      const plotWrap = document.createElement("div");
      plotWrap.className = "plot-wrap";
      plotWrap.appendChild(plot);
      card.appendChild(plotWrap);
      charted = true;
    }

    const table = document.createElement("table");
    table.className = "data-table";
    if (res.rows.length > 0) {
      table.innerHTML = `
        <thead><tr>${cols.map((c) => `<th>${escapeHtml(c)}</th>`).join("")}</tr></thead>
        <tbody>
          ${res.rows
            .slice(0, charted ? 100 : 15)
            .map((row) => `<tr>${row.map((cell, i) => `<td>${escapeHtml(formatCell(cols[i], cell))}</td>`).join("")}</tr>`)
            .join("")}
        </tbody>
      `;
      if (!charted) card.appendChild(table);
    }

    if (res.sql) {
      const details = document.createElement("details");
      details.style.marginTop = "8px";
      details.innerHTML = `<summary style="font-size:11px;color:#8b92a1;cursor:pointer">${charted ? "Data and SQL" : "SQL"} (${res.row_count ?? 0} rows)</summary>`;
      if (charted && res.rows.length > 0) details.appendChild(table);
      const pre = document.createElement("pre");
      pre.textContent = res.sql;
      details.appendChild(pre);
      card.appendChild(details);
    }
    container.appendChild(card);
    return;
  }

  if (event.name === "search_text" && res.results) {
    const list = document.createElement("div");
    list.className = "event-list";
    list.style.marginTop = "8px";
    for (const item of res.results.slice(0, 10)) {
      const el = document.createElement("div");
      el.className = "event-item";
      el.innerHTML = `
        <div><strong>${escapeHtml(String(item.title ?? ""))}</strong>
          <span style="color:#8b92a1"> · ${escapeHtml(String(item.logical_day ?? ""))} (${escapeHtml(String(item.doc_type ?? ""))})</span>
        </div>
        <div style="color:#9ca3af;margin-top:3px">${escapeHtml(String(item.snippet ?? ""))}</div>
      `;
      list.appendChild(el);
    }
    card.appendChild(list);
    container.appendChild(card);
  }
}
