import * as Plot from "@observablehq/plot";
import { escapeHtml, formatDuration } from "../format";
import type { AskStreamEvent, CompareGroup } from "../types";

type ToolResult = NonNullable<AskStreamEvent["result"]>;

function groupText(g: CompareGroup): string {
  if (!g.n) return "no days";
  return `${g.mean_text ?? String(g.mean)} on average · ${g.n} day${g.n === 1 ? "" : "s"}`;
}

function compareBlock(res: ToolResult, container: HTMLElement): HTMLElement {
  const wrap = document.createElement("div");
  const yes = res.condition_true!;
  const no = res.condition_false!;
  const lagText = res.lag ? `, outcome read ${res.lag} day${res.lag === 1 ? "" : "s"} later` : "";
  wrap.innerHTML = `
    <div class="compare-groups">
      <div><div class="kpi-label">When ${escapeHtml(res.condition ?? "")}</div><div class="compare-value">${escapeHtml(groupText(yes))}</div></div>
      <div><div class="kpi-label">Otherwise</div><div class="compare-value">${escapeHtml(groupText(no))}</div></div>
      <div><div class="kpi-label">Difference</div><div class="compare-value">${escapeHtml(res.difference_text ?? (res.difference != null ? String(res.difference) : "—"))}</div></div>
    </div>
    <div class="card-sub">${escapeHtml(res.outcome ?? "")}${escapeHtml(lagText)} · ${res.excluded_days ?? 0} days skipped for missing data</div>
    ${res.reliable ? "" : `<div class="compare-note">${escapeHtml(res.note ?? "Too few days to trust.")}</div>`}
  `;
  const duration = res.unit === "duration";
  const points = (res.points ?? []).map((p) => ({
    ...p,
    label: p.group ? "When true" : "Otherwise",
    shown: duration ? p.value / 3600 : p.value,
  }));
  if (points.length >= 2) {
    const plotWrap = document.createElement("div");
    plotWrap.className = "plot-wrap";
    plotWrap.appendChild(
      Plot.plot({
        width: Math.max(420, container.clientWidth ? container.clientWidth - 40 : 720),
        height: 140,
        marginLeft: 90,
        marginBottom: 34,
        x: { label: duration ? "Hours" : res.outcome ?? null, labelArrow: "none", grid: true },
        y: { label: null, domain: ["When true", "Otherwise"] },
        marks: [
          Plot.dot(points, {
            x: "shown",
            y: "label",
            fill: (d) => (d.group ? "#a855f7" : "#64748b"),
            r: 4,
            title: (d) => `${d.day}${d.outcome_day !== d.day ? ` → ${d.outcome_day}` : ""}: ${duration ? formatDuration(d.value) : d.value}`,
          }),
          Plot.tickX(
            points,
            Plot.groupY({ x: "mean" }, { x: "shown", y: "label", stroke: "#e6e8ec", strokeWidth: 2 })
          ),
        ],
      })
    );
    wrap.appendChild(plotWrap);
  }
  const details = document.createElement("details");
  details.style.marginTop = "8px";
  details.innerHTML = `<summary style="font-size:11px;color:#8b92a1;cursor:pointer">Split (${points.length} days)</summary>`;
  const pre = document.createElement("pre");
  pre.textContent = `condition: ${res.condition}\noutcome: ${res.outcome}\nlag: ${res.lag ?? 0}`;
  details.appendChild(pre);
  wrap.appendChild(details);
  return wrap;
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

  if (event.name === "compare" && res.points && res.condition_true && res.condition_false) {
    card.appendChild(compareBlock(res, container));
    container.appendChild(card);
    return;
  }

  if (event.name === "query" && res.columns && res.rows) {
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

  if (event.name === "search" && res.results) {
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
