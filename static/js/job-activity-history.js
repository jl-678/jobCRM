(() => {
  const history = document.getElementById('job-activity-history');
  if (!history) return;

  const entries = history.querySelectorAll('details[data-activity]');
  if (!entries.length) return;
  history.querySelectorAll('[data-history-toggle]').forEach((button) => {
    button.hidden = false;
    button.addEventListener('click', () => {
      entries.forEach((entry) => {
        entry.open = button.dataset.historyToggle === 'expand';
      });
    });
  });
})();
