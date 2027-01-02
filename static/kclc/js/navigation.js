(() => {
  const panel = document.getElementById("site-menu");
  const trigger = document.getElementById("menu-trigger");
  const close = panel.querySelector(".menu-close");
  let openedHere = false;
  function sync() {
    const active = location.hash === "#site-menu";
    trigger.setAttribute("aria-expanded", String(active));
    for (const element of document.querySelectorAll(".header-inner, main, footer, .skip")) {
      element.inert = active;
    }
    if (active) close.focus();
    else if (openedHere) {
      trigger.focus({preventScroll:true});
      openedHere = false;
    }
  }
  trigger.addEventListener("click", () => { openedHere = true; });
  function dismiss(event) {
    event.preventDefault();
    if (openedHere) history.back();
    else {
      history.replaceState(null, "", location.pathname + location.search);
      sync();
      trigger.focus();
    }
  }
  close.addEventListener("click", dismiss);
  panel.addEventListener("keydown", event => {
    if (event.key === "Escape") dismiss(event);
  });
  window.addEventListener("hashchange",sync);
  sync();
})();
