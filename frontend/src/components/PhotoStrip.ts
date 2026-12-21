import { escapeHtml, formatClock } from "../format";
import type { PhotoRef } from "../types";

const MAX_THUMBS = 8;

function places(photos: PhotoRef[]): string {
  const runs: { place: string; first: string; last: string }[] = [];
  for (const p of photos) {
    const last = runs[runs.length - 1];
    if (last && last.place === p.place) last.last = p.time_local;
    else runs.push({ place: p.place, first: p.time_local, last: p.time_local });
  }
  return runs
    .map((r) => {
      const time = r.first === r.last ? formatClock(r.first) : `${formatClock(r.first)}–${formatClock(r.last)}`;
      return r.place ? `${escapeHtml(r.place)} · ${time}` : time;
    })
    .join(", ");
}

export function photoStripHtml(photos: PhotoRef[] | undefined): string {
  if (!photos?.length) return "";
  const shown = photos.length > MAX_THUMBS ? photos.filter((_, i) => i % Math.ceil(photos.length / MAX_THUMBS) === 0) : photos;
  return `
    <div class="photo-strip">
      <div class="photo-thumbs">${shown
        .map(
          (p) => `<a href="/api/photos/${encodeURIComponent(p.id)}.jpg" target="_blank" rel="noopener" title="${escapeHtml(
            formatClock(p.time_local)
          )}"><img src="/api/photos/${encodeURIComponent(p.id)}.jpg" alt="" loading="lazy"></a>`
        )
        .join("")}${photos.length > shown.length ? `<span class="photo-more">${photos.length} photos</span>` : ""}</div>
      <div class="photo-places">${places(photos)}</div>
    </div>`;
}
