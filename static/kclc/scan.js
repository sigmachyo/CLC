(async () => {
  if (!window.BarcodeDetector || !navigator.mediaDevices?.getUserMedia) return;
  const formats = await BarcodeDetector.getSupportedFormats().catch(() => []);
  if (!formats.includes("qr_code")) return;
  const detector = new BarcodeDetector({formats: ["qr_code"]});
  const button = document.getElementById("start-camera");
  const video = document.getElementById("feed");
  const message = document.getElementById("camera-message");
  const field = document.getElementById("scan");
  document.getElementById("camera").hidden = false;
  let generation = 0;
  function stop() {
    generation++;
    video.srcObject?.getTracks().forEach(track => track.stop());
    video.srcObject = null;
    video.hidden = true;
    button.textContent = "Сканировать камерой";
  }
  window.addEventListener("pagehide", stop);
  document.addEventListener("visibilitychange", () => { if (document.hidden) stop(); });
  button.addEventListener("click", async () => {
    if (video.srcObject) return stop();
    const current = ++generation;
    message.textContent = "";
    button.disabled = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({video: {facingMode: {ideal: "environment"}}});
      if (current !== generation) return stream.getTracks().forEach(track => track.stop());
      video.srcObject = stream;
      video.hidden = false;
      await video.play();
      button.textContent = "Остановить камеру";
      button.disabled = false;
      while (current === generation) {
        const codes = await detector.detect(video);
        if (current !== generation) return;
        if (codes.length === 1 && /^K1\.[a-zA-Z0-9_-]{43}$/.test(codes[0].rawValue)) {
          stop();
          field.value = codes[0].rawValue;
          field.form.requestSubmit();
          return;
        }
        await new Promise(resolve => setTimeout(resolve, 200));
      }
    } catch {
      if (current === generation) {
        stop();
        message.textContent = "Камера недоступна. Используйте отдельный сканер.";
      }
    } finally {
      button.disabled = false;
    }
  });
})();
