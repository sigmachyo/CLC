for (const player of document.querySelectorAll("[data-player]")) {
  const screen = player.querySelector(".player-screen");
  const buttons = [...player.querySelectorAll("[data-embed]")];
  if (!buttons.length) screen.hidden = true;
  player.querySelector("[data-play]").addEventListener("click", () => buttons[0]?.click());
  for (const button of buttons) {
    button.addEventListener("click", () => {
      if (button.getAttribute("aria-pressed") === "true") return;
      const frame = document.createElement("iframe");
      frame.src = button.dataset.embed;
      frame.title = button.dataset.title;
      frame.allow = "encrypted-media; fullscreen; picture-in-picture";
      frame.allowFullscreen = true;
      frame.referrerPolicy = "strict-origin-when-cross-origin";
      screen.replaceChildren(frame);
      for (const option of buttons) option.setAttribute("aria-pressed", String(option === button));
    });
  }
}
