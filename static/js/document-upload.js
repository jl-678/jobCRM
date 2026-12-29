(() => {
  const rows = document.getElementById('document-rows');
  const template = document.getElementById('document-row-template');
  const add = document.getElementById('add-document-row');
  const total = document.getElementById('id_documents-TOTAL_FORMS');
  const max = document.getElementById('id_documents-MAX_NUM_FORMS');
  if (!rows || !template || !add || !total || !max) return;

  add.hidden = false;
  const updateLimit = () => { add.disabled = Number(total.value) >= Number(max.value); };
  updateLimit();
  add.addEventListener('click', () => {
    if (Number(total.value) >= Number(max.value)) return;
    const index = Number(total.value);
    rows.insertAdjacentHTML('beforeend', template.innerHTML.replace(/__prefix__/g, String(index)));
    total.value = String(index + 1);
    updateLimit();
    document.getElementById(`id_documents-${index}-file`).focus();
  });
})();
