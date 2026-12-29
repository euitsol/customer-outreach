// Edit script page: mark changed prompts, bring the original back, and show everything the AI is told.
(function () {
  document.querySelectorAll('[data-prompt]').forEach(function (box) {
    const text = box.querySelector('textarea'), reset = box.querySelector('[data-reset]'), pill = box.querySelector('[data-changed]');
    function mark() {
      reset.hidden = pill.hidden = text.value.trim() === text.dataset.original.trim();
    }
    text.addEventListener('input', mark);
    reset.addEventListener('click', function () { text.value = text.dataset.original; mark(); text.focus(); });
  });

  const button = document.getElementById('preview-script'), out = document.getElementById('script-preview');
  button.addEventListener('click', async function () {
    const about = out.querySelector('[data-about]'), pre = out.querySelector('pre');
    button.disabled = true;
    out.hidden = false;
    pre.hidden = true;
    about.textContent = 'One moment...';
    try {
      const got = await (await fetch(button.dataset.url, {method: 'POST', body: new FormData(button.form)})).json();
      about.textContent = got.error || (got.example ? 'A phone call to ' + got.example + ', as an example. Not saved yet.'
        : 'A phone call to somebody without a company, as an example. Not saved yet.');
      pre.textContent = got.brief || '';
      pre.hidden = !got.brief;
    } catch (e) {
      about.textContent = 'Could not load it. Reload the page and try again.';
    }
    button.disabled = false;
    out.scrollIntoView({behavior: 'smooth', block: 'nearest'});
  });
})();
