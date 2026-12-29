(() => {
  function prepareLink(link) {
    if (['http:', 'https:'].includes(link.protocol) && link.origin !== window.location.origin) {
      link.target = '_blank';
      link.relList.add('noopener', 'noreferrer');
    }
  }

  function prepareLinks(root) {
    if (root.matches && root.matches('a[href]')) prepareLink(root);
    root.querySelectorAll('a[href]').forEach(prepareLink);
  }

  // Prepare both the initial page and content loaded by HTMX.
  prepareLinks(document);
  document.addEventListener('htmx:load', (event) => prepareLinks(event.detail.elt));

  // Capture activation as well, so newly inserted links are covered immediately.
  function prepareClickedLink(event) {
    const link = event.target.closest && event.target.closest('a[href]');
    if (link) prepareLink(link);
  }
  document.addEventListener('click', prepareClickedLink, true);
  document.addEventListener('auxclick', prepareClickedLink, true);
})();
