// The theme, applied before the first paint: a classic script in <head>, not a
// module, because a module runs after the page is already drawn and the wrong
// colours would flash. Three states: the system's choice, light, dark.
(() => {
  const KEY = 'router:theme';
  const NEXT = { auto: 'light', light: 'dark', dark: 'auto' };
  const FACE = { auto: ['◐', 'как в системе'], light: ['☀', 'светлая'], dark: ['☾', 'тёмная'] };
  const root = document.documentElement;

  let theme = 'auto';
  try {
    const saved = window.localStorage.getItem(KEY);
    if (NEXT[saved]) theme = saved;
  } catch (_) { /* private mode: the system decides */ }

  function apply() {
    if (theme === 'auto') delete root.dataset.theme;
    else root.dataset.theme = theme;
    const button = document.getElementById('theme');
    if (!button) return;
    const [mark, word] = FACE[theme];
    button.textContent = mark;
    button.title = `Тема: ${word}`;
    button.setAttribute('aria-label', button.title);
  }

  apply();
  document.addEventListener('DOMContentLoaded', () => {
    apply();
    document.getElementById('theme')?.addEventListener('click', () => {
      theme = NEXT[theme];
      try { window.localStorage.setItem(KEY, theme); } catch (_) { /* this page only */ }
      apply();
    });
  });
})();
