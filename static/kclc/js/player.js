let stopInlinePlayer;
for (const player of document.querySelectorAll("[data-player]")) {
  const screen = player.querySelector(".player-screen");
  const prompt = [...screen.children];
  const buttons = [...player.querySelectorAll("[data-embed]")];
  if (!buttons.length) screen.hidden = true;
  player.querySelector("[data-play]").addEventListener("click", () => buttons[0]?.click());
  for (const button of buttons) {
    button.addEventListener("click", () => {
      if (button.getAttribute("aria-pressed") === "true") return;
      stopInlinePlayer?.();
      playSource(screen, button.dataset.embed, button.dataset.title);
      for (const option of buttons) option.setAttribute("aria-pressed", String(option === button));
      stopInlinePlayer = () => {
        screen.querySelector("audio")?.pause();
        screen.replaceChildren(...prompt);
        button.setAttribute("aria-pressed", "false");
        stopInlinePlayer = undefined;
      };
    });
  }
}
function playSource(screen, url, title) {
  if (url.startsWith("https://podster.fm/episodes/")) {
    const audio = document.createElement("audio");
    audio.controls = true;
    audio.setAttribute("aria-label", title);
    audio.src = url;
    const message = document.createElement("span");
    message.setAttribute("role", "status");
    audio.addEventListener("error", () => {
      message.textContent = "Не удалось загрузить звук. Проверьте подключение и откройте выпуск ещё раз.";
    });
    screen.replaceChildren(audio, message);
    audio.play().catch(() => {});
    return;
  }
  const frame = document.createElement("iframe");
  frame.src = url;
  frame.title = title;
  frame.allow = "encrypted-media; fullscreen; picture-in-picture";
  frame.allowFullscreen = true;
  frame.referrerPolicy = "strict-origin-when-cross-origin";
  screen.replaceChildren(frame);
}


const dialog = document.querySelector("[data-quick-player]");
if (typeof dialog?.showModal === "function") {
  const title = dialog.querySelector("h2");
  const screen = dialog.querySelector(".player-screen");
  const details = dialog.querySelector(".media-dialog-details");
  let opener = null;
  for (const button of document.querySelectorAll("[data-quick-embed]")) {
    button.hidden = false;
    button.addEventListener("click", () => {
      const card = button.closest(".record-entry").querySelector("a.record");
      title.textContent = card.querySelector("h3").textContent;
      details.href = card.href;
      opener = button;
      stopInlinePlayer?.();
      dialog.classList.toggle("audio-player", button.dataset.kind === "podcast");
      dialog.showModal();
      playSource(screen, button.dataset.quickEmbed, title.textContent);
    });
  }
  dialog.addEventListener("close", () => {
    screen.querySelector("audio")?.pause();
    screen.replaceChildren();
    opener?.focus();
    opener = null;
  });
}
