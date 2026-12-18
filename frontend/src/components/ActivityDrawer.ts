import { fetchActivityDetail, reassignAlias, updateSubject, updateActivityTitle } from "../api";
import { CATEGORIES, SUBJECT_TYPES, escapeHtml, formatDuration } from "../format";
import type { ActivityDetail } from "../types";

export async function openActivityDrawer(
  root: HTMLElement,
  activityId: number,
  onChanged: () => void
): Promise<void> {
  const backdrop = document.createElement("div");
  backdrop.className = "drawer-backdrop";
  backdrop.innerHTML = `<div class="drawer"><div class="empty-msg">Loading activity...</div></div>`;
  root.appendChild(backdrop);

  backdrop.addEventListener("click", (ev) => {
    if (ev.target === backdrop) backdrop.remove();
  });

  let detail: ActivityDetail;
  try {
    detail = await fetchActivityDetail(activityId);
  } catch (err) {
    backdrop.innerHTML = `<div class="drawer"><p>Failed to load activity.</p></div>`;
    return;
  }

  const drawer = backdrop.querySelector(".drawer") as HTMLElement;
  const uniqueIdentifiers = Array.from(new Set(detail.events.map((e) => e.identifier)));

  drawer.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center">
      <div>
        <div style="font-size:16px;font-weight:600">${
          detail.main_subject_id != null
            ? `<a class="subject-link" href="#/subject/${detail.main_subject_id}">${escapeHtml(detail.main_subject)}</a>`
            : escapeHtml(detail.main_subject)
        }</div>
        <div class="card-sub">${detail.start_local.slice(0, 16).replace("T", " ")} – ${detail.end_local.slice(11, 16)} · ${formatDuration(detail.focused_secs)}</div>
      </div>
      <button class="btn" id="drawer-close">Close</button>
    </div>

    <div>
      <div class="kpi-label">Title (${detail.title_source})</div>
      <div class="drawer-row">
        <input type="text" id="activity-title-input" value="${escapeHtml(detail.title)}" style="flex:1">
        <button class="btn" id="activity-title-save">Save</button>
      </div>
    </div>

    ${
      detail.main_subject_id != null
        ? `<div>
            <div class="kpi-label">Main Subject</div>
            <div class="drawer-row" style="flex-wrap:wrap">
              <input type="text" id="ent-name-input" value="${escapeHtml(detail.main_subject)}" style="flex:1;min-width:140px">
              <select id="ent-type-select">
                ${SUBJECT_TYPES.map((t) => `<option value="${t}" ${t === detail.main_subject_type ? "selected" : ""}>${t}</option>`).join("")}
              </select>
              <select id="ent-cat-select">
                ${CATEGORIES.map((c) => `<option value="${c}" ${c === detail.category ? "selected" : ""}>${c}</option>`).join("")}
              </select>
              <button class="btn" id="ent-save">Update Subject</button>
            </div>
          </div>`
        : ""
    }

    <div>
      <div class="kpi-label">Identifiers in Activity</div>
      <div style="display:flex;flex-direction:column;gap:8px">
        ${uniqueIdentifiers
          .map(
            (ident, i) => `
          <div class="drawer-row" style="flex-wrap:wrap">
            <code style="font-size:12px;min-width:120px">${escapeHtml(ident)}</code>
            <input type="text" id="alias-name-${i}" placeholder="Subject name" style="flex:1;min-width:110px">
            <select id="alias-cat-${i}">
              ${CATEGORIES.map((c) => `<option value="${c}">${c}</option>`).join("")}
            </select>
            <button class="btn alias-save" data-idx="${i}" data-ident="${escapeHtml(ident)}">Assign</button>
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
                <strong>${escapeHtml(ev.subject)}</strong>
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
  drawer.querySelector(".subject-link")?.addEventListener("click", () => backdrop.remove());

  drawer.querySelector("#activity-title-save")?.addEventListener("click", async () => {
    const input = drawer.querySelector("#activity-title-input") as HTMLInputElement;
    if (!input.value.trim()) return;
    await updateActivityTitle(detail.id, input.value.trim());
    onChanged();
    backdrop.remove();
  });

  drawer.querySelector("#ent-save")?.addEventListener("click", async () => {
    if (detail.main_subject_id == null) return;
    const name = (drawer.querySelector("#ent-name-input") as HTMLInputElement).value.trim();
    const type = (drawer.querySelector("#ent-type-select") as HTMLSelectElement).value;
    const category = (drawer.querySelector("#ent-cat-select") as HTMLSelectElement).value;
    await updateSubject(detail.main_subject_id, { name, type, category });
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
