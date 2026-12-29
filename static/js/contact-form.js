(() => {
  const company = document.getElementById('id_company');
  const job = document.getElementById('id_job');
  if (!company || !job) return;
  const createCompany = document.getElementById('id_create_company');
  const jobField = job.closest('[data-existing-job]');
  const options = Array.from(job.options);
  function filterJobs() {
    const creatingCompany = Boolean(createCompany && createCompany.checked);
    job.disabled = creatingCompany;
    if (jobField) jobField.hidden = creatingCompany;
    if (creatingCompany) job.value = '';
    const selected = job.value;
    const available = options.filter(option => !option.value || !company.value
      || option.dataset.company === company.value);
    job.replaceChildren(...available);
    job.value = available.some(option => option.value === selected) ? selected : '';
  }
  company.addEventListener('change', filterJobs);
  if (createCompany) createCompany.addEventListener('change', filterJobs);
  filterJobs();
})();
