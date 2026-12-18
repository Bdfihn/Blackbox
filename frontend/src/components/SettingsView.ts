import { fetchHealth, fetchSettings, saveSettings } from "../api";
import { escapeHtml, formatRangeLabel } from "../format";
import type { SettingsInfo, SourceStatus } from "../types";

const MODEL_ROLES: Array<[string, string]> = [
  ["title", "Activity titles"],
  ["classify", "Subject naming"],
  ["ask", "Ask"],
  ["summarize", "AI session summaries"],
];

const SOURCE_NAMES: Record<string, string> = {
  activitywatch: "ActivityWatch",
  git: "Git",
  claude_code: "Claude Code",
  agy: "Antigravity",
  iphone_health: "iPhone Health",
  iphone_social: "iPhone Messages",
};

function hourLabel(h: number): string {
  return `${String(h).padStart(2, "0")}:00`;
}

function ago(iso: string | null): string {
  if (!iso) return "—";
  const mins = Math.round((Date.now() - Date.parse(iso)) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hours = Math.round(mins / 60);
  return hours < 48 ? `${hours}h ago` : `${Math.round(hours / 24)} days ago`;
}

function sourceRow(s: SourceStatus, year: number): string {
  const state = s.ok === false ? "bad" : s.ok ? "good" : "idle";
  const stateText = s.ok === false ? "Failing" : s.ok ? "OK" : "Not run yet";
  return `
    <tr>
      <td>${escapeHtml(SOURCE_NAMES[s.name] ?? s.name)}</td>
      <td><span class="status-dot ${state}"></span>${stateText}${
        s.error ? `<div class="run-detail">${escapeHtml(s.error.slice(0, 160))}</div>` : ""
      }</td>
      <td class="muted">${ago(s.last_run)}</td>
      <td class="muted">${s.first_day && s.last_day ? formatRangeLabel(s.first_day, s.last_day, year) : "—"}</td>
    </tr>`;
}

export async function mountSettings(root: HTMLElement): Promise<void> {
  root.innerHTML = `<div class="empty-msg">Loading...</div>`;
  let info: SettingsInfo;
  try {
    info = await fetchSettings();
  } catch {
    root.innerHTML = `<div class="empty-msg">Couldn't load settings</div>`;
    return;
  }
  const year = new Date().getFullYear();
  const modelOptions = (current: string) =>
    [...new Set([current, ...info.available_models])]
      .map((m) => `<option ${m === current ? "selected" : ""}>${escapeHtml(m)}</option>`)
      .join("");

  root.innerHTML = `
    <div class="settings-wrap">
      <div class="card">
        <div class="card-header"><div class="card-title">General</div></div>
        <label class="setting-row">
          <span>Day starts at</span>
          <select data-boundary>
            ${Array.from({ length: 24 }, (_, h) => `<option value="${h}" ${h === info.day_boundary_hour ? "selected" : ""}>${hourLabel(h)}</option>`).join("")}
          </select>
        </label>
      </div>

      <div class="card">
        <div class="card-header">
          <div class="card-title">Models</div>
          <div class="card-sub"><span class="status-dot ${info.ollama_ok ? "good" : "bad"}"></span>Ollama ${info.ollama_ok ? "connected" : "unreachable"}</div>
        </div>
        ${MODEL_ROLES.map(
          ([role, label]) => `
          <label class="setting-row">
            <span>${label}</span>
            <select data-model="${role}">${modelOptions(info.models[role])}</select>
          </label>`
        ).join("")}
      </div>

      <div class="settings-actions">
        <button class="btn primary" data-save disabled>Save</button>
        <span class="muted" data-save-state></span>
      </div>

      <div class="card">
        <div class="card-header"><div class="card-title">Sources</div></div>
        <table class="source-table">
          <thead><tr><th>Source</th><th>Status</th><th>Last sync</th><th>Data</th></tr></thead>
          <tbody>${info.sources.map((s) => sourceRow(s, year)).join("")}</tbody>
        </table>
      </div>
    </div>
  `;

  const saveBtn = root.querySelector("[data-save]") as HTMLButtonElement;
  const stateEl = root.querySelector("[data-save-state]") as HTMLElement;
  const boundaryEl = root.querySelector("[data-boundary]") as HTMLSelectElement;
  const modelEls = [...root.querySelectorAll<HTMLSelectElement>("[data-model]")];

  const pending = () => {
    const patch: { day_boundary_hour?: number; models?: Record<string, string> } = {};
    const hour = Number(boundaryEl.value);
    if (hour !== info.day_boundary_hour) patch.day_boundary_hour = hour;
    const models = Object.fromEntries(
      modelEls.filter((el) => el.value !== info.models[el.dataset.model as string]).map((el) => [el.dataset.model as string, el.value])
    );
    if (Object.keys(models).length) patch.models = models;
    return patch;
  };

  root.querySelectorAll("select").forEach((el) =>
    el.addEventListener("change", () => {
      saveBtn.disabled = Object.keys(pending()).length === 0;
    })
  );

  saveBtn.addEventListener("click", async () => {
    const patch = pending();
    if (
      patch.day_boundary_hour != null &&
      !confirm(`Start days at ${hourLabel(patch.day_boundary_hour)}? All history is regrouped into new days and activities are rebuilt.`)
    ) {
      return;
    }
    saveBtn.disabled = true;
    stateEl.textContent = "Restarting...";
    try {
      await saveSettings(patch);
    } catch (err) {
      stateEl.textContent = String(err);
      saveBtn.disabled = false;
      return;
    }
    await new Promise((r) => setTimeout(r, 1500));
    for (let i = 0; i < 60; i++) {
      try {
        await fetchHealth();
        location.reload();
        return;
      } catch {
        await new Promise((r) => setTimeout(r, 1000));
      }
    }
    stateEl.textContent = "Blackbox didn't come back. Check the container.";
  });
}
