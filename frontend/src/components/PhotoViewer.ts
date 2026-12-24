export function photoSrc(id: string): string {
  return `/api/photos/${encodeURIComponent(id)}.jpg`;
}

export function openPhoto(id: string): void {
  const returnTo = document.activeElement as HTMLElement | null;
  const viewer = document.createElement("div");
  viewer.className = "photo-viewer";
  viewer.setAttribute("role", "dialog");
  viewer.setAttribute("aria-modal", "true");
  viewer.setAttribute("aria-label", "Photo");
  viewer.tabIndex = -1;
  const img = document.createElement("img");
  img.src = photoSrc(id);
  img.alt = "";
  viewer.appendChild(img);

  const close = () => {
    window.removeEventListener("keydown", onKey, true);
    viewer.remove();
    returnTo?.focus({ preventScroll: true });
  };
  const onKey = (ev: KeyboardEvent) => {
    ev.stopPropagation();
    if (ev.key === "Escape") close();
    else if (ev.key === "Tab") ev.preventDefault();
  };
  viewer.addEventListener("click", close);
  window.addEventListener("keydown", onKey, true);
  document.body.appendChild(viewer);
  viewer.focus();
}

export function mountPhotoViewer(): void {
  document.addEventListener("click", (ev) => {
    const thumb = (ev.target as HTMLElement).closest<HTMLElement>("[data-photo]");
    if (thumb) openPhoto(thumb.dataset.photo as string);
  });
}
