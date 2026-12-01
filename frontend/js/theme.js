(() => {
  const root = document.documentElement;
  const buttons = [...document.querySelectorAll('[data-theme-choice]')];

  function applyTheme(theme, persist = false) {
    const selectedTheme = theme === 'blue' ? 'blue' : 'pink';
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
