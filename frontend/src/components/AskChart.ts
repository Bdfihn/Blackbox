import * as Plot from "@observablehq/plot";
import type { AskStreamEvent } from "../types";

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
      const slope = res.stats.slope;
      const intercept = res.stats.intercept;
      const trendMarks =
        slope != null && intercept != null
          ? (() => {
              const xs = res.points.map((p) => p.a);
              const minX = Math.min(...xs);
              const maxX = Math.max(...xs);
              const linePts = [
                { a: minX, b: slope * minX + intercept },
                { a: maxX, b: slope * maxX + intercept },
              ];
              return [Plot.line(linePts, { x: "a", y: "b", stroke: "#f97316", strokeDasharray: "4,4" })];
            })()
          : [];
      const plot = Plot.plot({
        width: Math.max(420, container.clientWidth ? container.clientWidth - 40 : 720),
        height: 260,
        marginLeft: 56,
        marginBottom: 38,
        x: { label: res.chart?.x_label ?? "Series A", grid: true },
        y: { label: res.chart?.y_label ?? "Series B", grid: true },
        marks: [
          Plot.dot(res.points, {
            x: "a",
            y: "b",
            fill: "#3b82f6",
            r: 4,
            tip: true,
            title: (d) => `${d.day}: (${d.a}, ${d.b})`,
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
    if (res.chart && res.rows.length >= 2) {
      const plotWrap = document.createElement("div");
      plotWrap.className = "plot-wrap";
      const cols = res.columns;
      const objects = res.rows.map((r) => {
        const obj: Record<string, unknown> = {};
        cols.forEach((c, i) => {
          obj[c] = r[i];
        });
        return obj;
      });
      const width = Math.max(420, container.clientWidth ? container.clientWidth - 40 : 720);
      let plot: SVGSVGElement | HTMLElement;
      if (res.chart.type === "hbar" && res.chart.x && res.chart.y) {
        plot = Plot.plot({
          width,
          height: Math.max(140, objects.slice(0, 20).length * 26 + 34),
          marginLeft: 140,
          marginBottom: 32,
          x: { label: res.chart.x, grid: true },
          y: { label: null, domain: objects.slice(0, 20).map((o) => String(o[res.chart!.y!] ?? "")) },
          marks: [
            Plot.barX(objects.slice(0, 20), {
              x: res.chart.x,
              y: res.chart.y,
              fill: "#3b82f6",
              tip: true,
              rx: 3,
            }),
          ],
        });
      } else if (res.chart.type === "line" && res.chart.x && res.chart.y) {
        plot = Plot.plot({
          width,
          height: 240,
          marginLeft: 56,
          marginBottom: 36,
          x: { label: res.chart.x, tickRotate: -25 },
          y: { label: res.chart.y, grid: true },
          marks: [
            Plot.lineY(objects, { x: res.chart.x, y: res.chart.y, stroke: "#3b82f6", strokeWidth: 2 }),
            Plot.dot(objects, { x: res.chart.x, y: res.chart.y, fill: "#3b82f6", tip: true }),
          ],
        });
      } else if (res.chart.x && res.chart.y) {
        plot = Plot.plot({
          width,
          height: 240,
          marginLeft: 56,
          marginBottom: 36,
          x: { label: res.chart.x, tickRotate: -20 },
          y: { label: res.chart.y, grid: true },
          marks: [
            Plot.barY(objects, { x: res.chart.x, y: res.chart.y, fill: "#3b82f6", tip: true, rx: 3 }),
          ],
        });
      } else {
        plot = document.createElement("div");
      }
      plotWrap.appendChild(plot);
      card.appendChild(plotWrap);
    }

    if (res.rows.length > 0) {
      const table = document.createElement("table");
      table.className = "data-table";
      table.innerHTML = `
        <thead><tr>${res.columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("")}</tr></thead>
        <tbody>
          ${res.rows
            .slice(0, 15)
            .map(
              (row) =>
                `<tr>${row.map((cell) => `<td>${escapeHtml(cell == null ? "—" : String(cell))}</td>`).join("")}</tr>`
            )
            .join("")}
        </tbody>
      `;
      card.appendChild(table);
    }

    if (res.sql) {
      const details = document.createElement("details");
      details.style.marginTop = "8px";
      details.innerHTML = `<summary style="font-size:11px;color:#8b92a1;cursor:pointer">SQL (${res.row_count ?? 0} rows)</summary>`;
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

function escapeHtml(raw: string): string {
  return raw.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
