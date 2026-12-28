(() => {
  const api = window.PublicKeyCredential;
  if (!api?.parseRequestOptionsFromJSON || !api.parseCreationOptionsFromJSON ||
      !api.prototype.toJSON || !navigator.credentials) return;
  const form = document.getElementById("passkey");
  const button = form.querySelector("button");
  const status = document.getElementById("key-status");
  const data = JSON.parse(document.getElementById("key-options").textContent);
  button.disabled = false;
  status.textContent = "Запрос действует 90 секунд.";
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const key = data.user
        ? await navigator.credentials.create({publicKey: api.parseCreationOptionsFromJSON(data)})
        : await navigator.credentials.get({publicKey: api.parseRequestOptionsFromJSON(data)});
      form.elements.credential.value = JSON.stringify(key.toJSON());
      form.requestSubmit();
    } catch {
      status.textContent = "Проверка не завершена. Повторите попытку или войдите заново.";
      button.disabled = false;
    }
  });
})();
