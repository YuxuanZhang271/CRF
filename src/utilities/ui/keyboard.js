// Interrupt remains available even with focus inside a selector or limit field.
document.addEventListener('keydown', event => {
  if (event.code !== 'KeyI' || event.altKey || event.ctrlKey || event.metaKey ||
      event.shiftKey || event.isComposing) return;
  event.preventDefault();
  if (!event.repeat) document.getElementById('interrupt').click();
}, true);
