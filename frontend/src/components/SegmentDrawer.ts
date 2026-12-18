import { fetchSegmentDetail, reassignAlias, updateEntity, updateSegmentLabel } from "../api";
import { CATEGORIES, ENTITY_TYPES, formatDuration } from "../format";
import type { SegmentDetail } from "../types";

export async function openSegmentDrawer(
  root: HTMLElement,
  segmentId: number,
  onChanged: () => void
): Promise<void> {
  const backdrop = document.createElement("div");
  backdrop.className = "drawer-backdrop";
  backdrop.innerHTML = `<div class="drawer"><div class="empty-msg">Loading segment...</div></div>`;
  root.appendChild(backdrop);

  backdrop.addEventListener("click", (ev) => {
    if (ev.target === backdrop) backdrop.remove();
  });

  let detail: SegmentDetail;
  try {
    detail = await fetchSegmentDetail(segmentId);
  } catch (err) {
    backdrop.innerHTML = `<div class="drawer"><p>Failed to load segment.</p></div>`;
    return;
  }

  const drawer = backdrop.querySelector(".drawer") as HTMLElement;
  const uniqueIdentifiers = Array.from(new Set(detail.events.map((e) => e.identifier)));

  drawer.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center">
      <div>
        <div style="font-size:16px;font-weight:600">${escapeHtml(detail.primary_entity)}</div>
        <div class="card-sub">${detail.start_local.slice(0, 16).replace("T", " ")} – ${detail.end_local.slice(11, 16)} · ${formatDuration(detail.focused_secs)}</div>
      </div>
      <button class="btn" id="drawer-close">Close</button>
    </div>

    <div>
      <div class="kpi-label">Segment Label (${detail.label_source})</div>
      <div class="drawer-row">
        <input type="text" id="seg-label-input" value="${escapeAttr(detail.label)}" style="flex:1">
        <button class="btn" id="seg-label-save">Save</button>
      </div>
    </div>

    ${
      detail.primary_entity_id != null
        ? `<div>
            <div class="kpi-label">Primary Entity Classification</div>
            <div class="drawer-row" style="flex-wrap:wrap">
              <input type="text" id="ent-name-input" value="${escapeAttr(detail.primary_entity)}" style="flex:1;min-width:140px">
              <select id="ent-type-select">
                ${ENTITY_TYPES.map((t) => `<option value="${t}" ${t === detail.primary_entity_type ? "selected" : ""}>${t}</option>`).join("")}
              </select>
              <select id="ent-cat-select">
                ${CATEGORIES.map((c) => `<option value="${c}" ${c === detail.primary_category ? "selected" : ""}>${c}</option>`).join("")}
              </select>
              <button class="btn" id="ent-save">Update Entity</button>
            </div>
          </div>`
        : ""
    }

    <div>
      <div class="kpi-label">Identifiers in Segment</div>
      <div style="display:flex;flex-direction:column;gap:8px">
        ${uniqueIdentifiers
          .map(
            (ident, i) => `
          <div class="drawer-row" style="flex-wrap:wrap">
            <code style="font-size:12px;min-width:120px">${escapeHtml(ident)}</code>
            <input type="text" id="alias-name-${i}" placeholder="Entity name" style="flex:1;min-width:110px">
            <select id="alias-cat-${i}">
              ${CATEGORIES.map((c) => `<option value="${c}">${c}</option>`).join("")}
            </select>
            <button class="btn alias-save" data-idx="${i}" data-ident="${escapeAttr(ident)}">Assign</button>
          </div>`
          )
          .join("")}
      </div>
    </div>

    <div>
      <div class="kpi-label">Source Events (${detail.events.length})</div>
      <div class="event-list">
        ${detail.events
          .slice(0, 60)
          .map((ev) => {
            let extra = "";
            try {
              const meta = JSON.parse(ev.metadata || "{}");
              extra = meta.title || meta.message || meta.summary || meta.stage || "";
            } catch {
              extra = "";
            }
            return `
            <div class="event-item">
              <div style="display:flex;justify-content:space-between">
                <strong>${escapeHtml(ev.entity_name)}</strong>
                <span style="color:#8b92a1">${ev.start_local.slice(11, 16)} · ${ev.source} · ${formatDuration(ev.duration_secs)}</span>
              </div>
              ${extra ? `<div style="color:#9ca3af;margin-top:3px">${escapeHtml(String(extra).slice(0, 140))}</div>` : ""}
            </div>`;
          })
          .join("")}
      </div>
    </div>
  `;

  drawer.querySelector("#drawer-close")?.addEventListener("click", () => backdrop.remove());

  drawer.querySelector("#seg-label-save")?.addEventListener("click", async () => {
    const input = drawer.querySelector("#seg-label-input") as HTMLInputElement;
    if (!input.value.trim()) return;
    await updateSegmentLabel(detail.id, input.value.trim());
    onChanged();
    backdrop.remove();
  });

  drawer.querySelector("#ent-save")?.addEventListener("click", async () => {
    if (detail.primary_entity_id == null) return;
    const name = (drawer.querySelector("#ent-name-input") as HTMLInputElement).value.trim();
    const type = (drawer.querySelector("#ent-type-select") as HTMLSelectElement).value;
    const category = (drawer.querySelector("#ent-cat-select") as HTMLSelectElement).value;
    await updateEntity(detail.primary_entity_id, { name, type, category });
    onChanged();
    backdrop.remove();
  });

  drawer.querySelectorAll(".alias-save").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const idx = btn.getAttribute("data-idx");
      const ident = btn.getAttribute("data-ident") || "";
      const name = (drawer.querySelector(`#alias-name-${idx}`) as HTMLInputElement).value.trim();
      const cat = (drawer.querySelector(`#alias-cat-${idx}`) as HTMLSelectElement).value;
      if (!name) return;
      await reassignAlias(ident, { name, category: cat, type: "app" });
      onChanged();
      backdrop.remove();
    });
  });
}

function escapeHtml(raw: string): string {
  return raw.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function escapeAttr(raw: string): string {
  return escapeHtml(raw).replace(/"/g, "&quot;");
}
