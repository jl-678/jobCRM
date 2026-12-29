// Selecting a task carries its purpose forward; the user can then change it.
(() => {
  const task = document.getElementById('id_completed_task');
  const networking = document.getElementById('id_networking_type');
  const data = document.getElementById('task-networking-types');
  if (!task || !networking || !data || task.disabled) return;
  const types = JSON.parse(data.textContent);
  const company = document.getElementById('id_company');
  const job = document.getElementById('id_job');
  const options = Array.from(task.options);
  function filterTasks() {
    const selected = task.value;
    const companyId = company.value;
    const matching = options.filter(option => !option.value || !companyId
      || option.dataset.company === companyId);
    task.replaceChildren(...matching);
    task.value = matching.some(option => option.value === selected) ? selected : '';
  }
  if (company && job) {
    company.addEventListener('change', filterTasks);
    // Run after the relationship form has inferred the company from the job.
    job.addEventListener('change', () => queueMicrotask(filterTasks));
    filterTasks();
  }
  task.addEventListener('change', () => {
    if (types[task.value]) networking.value = types[task.value];
  });
})();
