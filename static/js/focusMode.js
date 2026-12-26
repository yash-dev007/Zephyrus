// Text fields match :focus-visible even after pointer clicks.
document.addEventListener('pointerdown', () => {
  document.documentElement.removeAttribute('data-keyboard');
}, true);
document.addEventListener('keydown', event => {
  if (event.key === 'Tab' || event.target.closest?.('button, a, [role="button"]')) {
    document.documentElement.setAttribute('data-keyboard', '');
  }
}, true);
