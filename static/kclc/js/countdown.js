for (const countdown of document.querySelectorAll("[data-countdown]")) {
  const target = Date.parse(countdown.dataset.countdown);
  if (!Number.isFinite(target)) continue;
  const fields = countdown.querySelectorAll("strong");
  function tick() {
    const remaining = Math.max(0, Math.ceil((target - Date.now()) / 1000));
    const values = [Math.floor(remaining / 86400), Math.floor(remaining / 3600) % 24,
      Math.floor(remaining / 60) % 60, remaining % 60];
    fields.forEach((field, index) => { field.textContent = String(values[index]).padStart(2, "0"); });
    if (remaining > 0) setTimeout(tick, 1000);
  }
  tick();
  countdown.hidden = false;
}
