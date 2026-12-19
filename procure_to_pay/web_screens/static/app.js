// Procure-to-Pay - the little JavaScript the screens use. Every page also works without it.
document.addEventListener("DOMContentLoaded", () => {
  // Ask before a decision that cannot be undone (approve, reject, revoke ...).
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });
  // Never submit a form twice by double-clicking.
  document.querySelectorAll("form").forEach((form) => {
    form.addEventListener("submit", () => {
      setTimeout(() => form.querySelectorAll("button[type=submit]").forEach((button) => { button.disabled = true; }), 0);
    });
  });
  // Selects marked data-auto-submit reload the page with the new choice (e.g. pick a supplier, then its items).
  document.querySelectorAll("select[data-auto-submit]").forEach((select) => {
    select.addEventListener("change", () => select.form.submit());
  });
  // Close the person menu when clicking elsewhere.
  document.addEventListener("click", (event) => {
    document.querySelectorAll("details.person-menu[open]").forEach((menu) => {
      if (!menu.contains(event.target)) menu.removeAttribute("open");
    });
  });
  // Copy buttons for a key shown once.
  document.querySelectorAll("[data-copy]").forEach((button) => {
    button.addEventListener("click", () => {
      navigator.clipboard.writeText(document.getElementById(button.dataset.copy).textContent.trim());
      button.textContent = "Copied";
    });
  });
});
