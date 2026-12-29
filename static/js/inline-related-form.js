(() => {
  document.querySelectorAll('[data-inline-section]').forEach(section => {
    const toggle = section.querySelector('input[type="checkbox"]');
    const fields = section.querySelector('[data-inline-fields]');
    const existingCompany = document.querySelector('[data-existing-company]');
    toggle.setAttribute('aria-controls', fields.id);
    function update() {
      fields.hidden = !toggle.checked;
      fields.disabled = !toggle.checked;
      toggle.setAttribute('aria-expanded', String(toggle.checked));
      if (existingCompany) {
        existingCompany.hidden = toggle.checked;
        existingCompany.querySelector('select').disabled = toggle.checked;
      }
    }
    toggle.addEventListener('change', update);
    update();
  });
})();
