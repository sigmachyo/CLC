(async () => {
  const formats = await window.BarcodeDetector?.getSupportedFormats().catch(() => []);
  const detector = formats?.includes("qr_code") ? new BarcodeDetector({formats: ["qr_code"]}) : null;
  const button = document.getElementById("start-camera");
  const video = document.getElementById("feed");
  const message = document.getElementById("camera-message");
  const field = document.getElementById("scan");
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d", {willReadFrequently: true});
  const photo = document.getElementById("camera-photo");
  function decodeFrame(frame, width, height) {
    const scale = Math.min(1, 1200 / Math.max(width, height));
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    context.drawImage(frame, 0, 0, canvas.width, canvas.height);
    const pixels = context.getImageData(0, 0, canvas.width, canvas.height);
    return window.jsQR(pixels.data, pixels.width, pixels.height)?.data;
  }
  function submit(code) {
    if (!/^K1\.[a-zA-Z0-9_-]{43}$/.test(code || "")) return false;
    stop();
    field.value = code;
    field.form.requestSubmit();
    return true;
  }
  button.hidden = !navigator.mediaDevices?.getUserMedia;
  photo.addEventListener("change", async () => {
    stop();
    const file = photo.files[0];
    if (!file) return;
    let img;
    try {
      img = await createImageBitmap(file);
      if (!submit(decodeFrame(img, img.width, img.height)))
        message.textContent = "QR билета не найден. Сделайте снимок ближе к экрану.";
    } catch {
      message.textContent = "Не удалось прочитать снимок. Попробуйте ещё раз.";
    } finally {
      img?.close();
      photo.value = "";
    }
  });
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
        const codes = detector ? await detector.detect(video).catch(() => []) : [];
        if (current !== generation) return;
        const code = codes.length === 1 ? codes[0].rawValue :
          !detector ? decodeFrame(video, video.videoWidth, video.videoHeight) : null;
        if (submit(code)) return;
        await new Promise(resolve => setTimeout(resolve, 200));
      }
    } catch {
      if (current === generation) {
        stop();
        message.textContent = "Проверьте разрешение на камеру или выберите «Проверить по снимку».";
      }
    } finally {
      button.disabled = false;
    }
  });
})();
