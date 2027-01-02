(() => {
  const panel = document.getElementById("site-menu");
  const trigger = document.getElementById("menu-trigger");
  const close = panel.querySelector(".menu-close");
  const header = trigger.closest(".site-header");
  const groups = header.querySelectorAll(".desktop-sections details");
  function closeGroups(event) {
    for (const group of groups) {
      if (group.open && !group.contains(event.target)) group.open = false;
    }
  }
  document.addEventListener("click", closeGroups);
  document.addEventListener("focusin", closeGroups);
  header.addEventListener("keydown", event => {
    const group = event.target.closest(".desktop-sections details[open]");
    if (group && event.key === "Escape") {
      group.open = false;
      group.querySelector("summary").focus();
    }
  });
  let openedHere = false;
  function sync() {
    const active = location.hash === "#site-menu";
    trigger.setAttribute("aria-expanded", String(active));
    for (const element of document.querySelectorAll(".header-inner, main, footer, .skip")) {
      element.inert = active;
    }
    if (active) {
      header.classList.remove("is-scrolled-away");
      close.focus();
    }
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

  if (!document.body.classList.contains("surface-public")) return;
  const desktop = matchMedia("(min-width: 960px)");
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  const homeRail = document.querySelector(".home-rail");
  const sectionLinks = [...(homeRail?.querySelectorAll("a") ?? [])].map(link => ({
    link,
    section: document.getElementById(link.hash.slice(1)),
  }));
  let lastY = Math.max(0, window.scrollY);
  let frame = 0;
  function updateScroll() {
    frame = 0;
    const y = Math.max(0, window.scrollY);
    if (!desktop.matches || reducedMotion.matches || y <= header.offsetHeight || y < lastY) {
      header.classList.remove("is-scrolled-away");
    } else if (y > lastY && location.hash !== "#site-menu" && !header.matches(":focus-within")) {
      header.classList.add("is-scrolled-away");
    }
    lastY = y;

    if (!homeRail?.offsetWidth) return;
    const readingLine = window.innerHeight * 0.4;
    const atBottom = Math.ceil(y + window.innerHeight) >= document.documentElement.scrollHeight;
    const current = atBottom ? sectionLinks.at(-1) : sectionLinks.findLast(
      ({section}) => section.getBoundingClientRect().top <= readingLine
    ) ?? sectionLinks[0];
    for (const item of sectionLinks) {
      if (item === current) item.link.setAttribute("aria-current", "location");
      else item.link.removeAttribute("aria-current");
    }
  }
  function scheduleScroll() {
    if (!frame) frame = requestAnimationFrame(updateScroll);
  }
  window.addEventListener("scroll", scheduleScroll, {passive: true});
  window.addEventListener("resize", scheduleScroll);
  reducedMotion.addEventListener("change", scheduleScroll);
  updateScroll();
})();
