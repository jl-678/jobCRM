(() => {
  const outreachStage = document.getElementById('id_outreach_stage');
  const saveActivity = document.getElementById('save-activity');
  const saveFollowUp = document.getElementById('save-follow-up');
  if (outreachStage && saveActivity && saveFollowUp) {
    function updateFollowUpAction() {
      const inSequence = ['touch_1', 'touch_2', 'touch_3'].includes(outreachStage.value);
      saveFollowUp.textContent = inSequence ? 'Save and Follow-up Sequence' : 'Save and Create Follow-Up';
      saveFollowUp.classList.toggle('btn-primary', inSequence);
      saveFollowUp.classList.toggle('btn-outline-primary', !inSequence);
      saveActivity.classList.toggle('btn-primary', !inSequence);
      saveActivity.classList.toggle('btn-outline-primary', inSequence);
    }
    outreachStage.addEventListener('change', updateFollowUpAction);
    updateFollowUpAction();
  }
  const source = document.getElementById('job-suggestions');
  const job = document.getElementById('id_job');
  const company = document.getElementById('id_company');
  if (!source || !job || !company) return;
  const jobs = JSON.parse(source.textContent);
  const jobOptions = Array.from(job.options);
  const jobCompanies = new Map(jobs.map(item => [item.id, item.company]));
  function filterJobs() {
    const selected = job.value;
    const options = jobOptions.filter(option => !option.value || !company.value
      || jobCompanies.get(option.value) === company.value);
    job.replaceChildren(...options);
    job.value = options.some(option => option.value === selected) ? selected : '';
  }
  const contactRows = Array.from(document.querySelectorAll('[data-contact-choice]'));
  const noContacts = document.querySelector('[data-no-contacts]');
  function updateContacts() {
    const selectedJob = jobs.find(item => item.id === job.value);
    const companyId = company.value || (selectedJob && selectedJob.company) || '';
    const jobId = selectedJob && (!companyId || selectedJob.company === companyId) ? selectedJob.id : '';
    let visible = 0;
    contactRows.forEach(row => {
      const input = row.querySelector('input');
      const relevant = (!companyId && !job.value)
        || (companyId && input.dataset.companies.split(' ').includes(companyId))
        || (jobId && input.dataset.jobs.split(' ').includes(jobId));
      // Keep saved or manually selected contacts visible so they can be removed.
      row.hidden = !relevant && !input.checked;
      row.querySelector('[data-contact-unrelated]').hidden = relevant || !input.checked;
      if (!row.hidden) visible += 1;
    });
    if (noContacts) noContacts.hidden = visible > 0;
  }
  contactRows.forEach(row => row.querySelector('input').addEventListener('change', updateContacts));
  let companyEdited = Boolean(company.value);
  company.addEventListener('change', () => {
    companyEdited = true;
    update(false);
    applicationOptions();
  });
  function update(suggestCompany) {
    filterJobs();
    const selected = jobs.find(item => item.id === job.value);
    if (suggestCompany && selected && !company.value && !companyEdited) {
      company.value = selected.company;
      filterJobs();
    }
    updateContacts();
    const existing = document.getElementById('existing-applications');
    existing.replaceChildren();
    if (document.getElementById('id_activity_type') && selected && selected.applications.length) {
      existing.append(document.createTextNode('Existing application activities: '));
      selected.applications.forEach(item => {
        const link = document.createElement('a');
        link.href = item.url;
        link.textContent = item.subject;
        existing.append(link, document.createTextNode(' '));
      });
    }
  }
  const activityType = document.getElementById('id_activity_type');
  function applicationOptions() {
    const selected = jobs.find(item => item.id === job.value);
    const applicable = activityType && activityType.value === 'application_submitted' && selected;
    document.querySelectorAll('[data-application-option]').forEach(row => {
      let visible = Boolean(applicable);
      if (row.dataset.applicationOption === 'confirm_additional_submission') visible = visible && selected.applications.length > 0;
      if (row.dataset.applicationOption === 'populate_date_applied') visible = visible && !selected.date_applied;
      row.hidden = !visible;
      row.querySelector('input').disabled = !visible;
    });
  }
  job.addEventListener('change', () => { update(true); applicationOptions(); });
  if (activityType) activityType.addEventListener('change', applicationOptions);
  update(false);
  applicationOptions();
})();
