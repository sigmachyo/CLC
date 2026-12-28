const share = document.getElementById("verse-share");
const link = document.getElementById("verse-link");
const message = document.getElementById("verse-status");
if (navigator.share || navigator.clipboard?.writeText) {
  share.hidden = false;
  share.addEventListener("click", async () => {
    try {
      if (navigator.share) {
        await navigator.share({title: document.title, url: link.href});
      } else {
        await navigator.clipboard.writeText(link.href);
        message.textContent = "Ссылка скопирована";
      }
    } catch (error) {
      if (error.name !== "AbortError") {
        message.textContent = "Скопируйте ссылку на этот день вручную.";
        link.focus();
      }
    }
  });
}
