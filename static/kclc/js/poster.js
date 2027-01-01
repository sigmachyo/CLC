for (const figure of document.querySelectorAll("[data-poster]")) {
  const image = figure.querySelector("img");
  if (!image || typeof HTMLDialogElement === "undefined") continue;
  const dialog = document.createElement("dialog");
  dialog.className = "poster-viewer";
  dialog.setAttribute("aria-label", "Полноразмерная афиша");
  const close = document.createElement("button");
  close.className = "button";
  close.type = "button";
  close.textContent = "Закрыть";
  const open = document.createElement("button");
  open.className = "poster-enlarge";
  open.type = "button";
  open.textContent = "Развернуть афишу";
  open.setAttribute("aria-haspopup", "dialog");
  figure.append(open, dialog);
  dialog.append(close);
  open.addEventListener("click", () => {
    if (!dialog.querySelector("img")) dialog.append(image.cloneNode(false));
    dialog.showModal();
    close.focus();
  });
  close.addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => open.focus({preventScroll:true}));
}
