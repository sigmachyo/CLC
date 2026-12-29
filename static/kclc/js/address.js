for (const box of document.querySelectorAll(".address-tools")) {
  const button = box.querySelector("button");
  const text = box.querySelector(".address-text");
  const status = box.querySelector('[role="status"]');
  button.hidden = false;
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text.textContent.trim());
      status.textContent = "Адрес скопирован";
    } catch {
      const range = document.createRange();
      range.selectNodeContents(text);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      status.textContent = "Скопируйте выделенный адрес вручную";
    }
  });
}
