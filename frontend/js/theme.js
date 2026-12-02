(() => {
  const root = document.documentElement;
  const buttons = [...document.querySelectorAll('[data-theme-choice]')];
  let transitionTimer;

  function applyTheme(theme, persist = false) {
    const selectedTheme = theme === 'mint' ? 'mint' : 'pink';

    if (persist) {
      root.classList.add('theme-changing');
      window.clearTimeout(transitionTimer);
    }

    root.dataset.theme = selectedTheme;

    buttons.forEach((button) => {
      const isActive = button.dataset.themeChoice === selectedTheme;
      button.classList.toggle('is-active', isActive);
      button.setAttribute('aria-pressed', String(isActive));
    });

    if (persist) {
      try {
        localStorage.setItem('kazan-map-theme', selectedTheme);
      } catch (error) {
        console.warn('Не удалось сохранить цветовую тему:', error);
      }
      transitionTimer = window.setTimeout(() => {
        root.classList.remove('theme-changing');
      }, 280);
    }

    window.dispatchEvent(new CustomEvent('themechange', {
      detail: { theme: selectedTheme }
    }));
  }

  buttons.forEach((button) => {
    button.addEventListener('click', () => applyTheme(button.dataset.themeChoice, true));
  });

  applyTheme(root.dataset.theme);
})();
