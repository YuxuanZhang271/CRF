// Read-only previews use the exact source timestamp shown in the stream snapshot.
(() => {
  const get = id => document.getElementById(id);
  const state = get('sn-state');
  let timer, closed = false;

  function preview(channel, frame, status) {
    const image = get('sn-' + channel);
    const label = get('sn-' + channel + '-status');
    function clear(text) {
      image.onload = image.onerror = null;
      image.hidden = true;
      image.removeAttribute('src');
      delete image.dataset.stamp;
      label.hidden = false;
      label.textContent = text;
    }
    if (!frame) {
      clear(status === 'Connected' ? 'No recent frame' : status || 'Unavailable');
      return;
    }
    if (image.dataset.stamp === frame.timestampNs || !image.complete) return;
    image.dataset.stamp = frame.timestampNs;
    image.onload = () => {
      image.hidden = false;
      label.hidden = true;
    };
    image.onerror = () => clear('Frame unavailable');
    image.src = '/api/scrub-nurse/' + channel + '?stamp=' + encodeURIComponent(frame.timestampNs);
  }

  function render(snapshot) {
    const {channels = {}, frames = {}, telemetry = {}, errors = {}} = snapshot || {};
    const total = Object.keys(channels).length;
    const online = Object.values(channels).filter(value => value === 'Connected').length;
    const simulated = Object.values(telemetry).some(s => s.data.source.kind === 'simulator') ||
      Object.values(frames).some(f => f.simulated);
    state.textContent = !snapshot ? 'Unavailable' : !total ? 'Disabled' :
      (simulated ? 'SIM · ' : '') + online + '/' + total + ' streams';
    state.dataset.live = String(total > 0 && online === total);
    get('sn-depth-label').textContent = !frames.depth ? 'Depth' :
      frames.depth.aligned ? 'Aligned depth' : 'Native depth';
    for (const channel of ['rgb', 'depth']) {
      preview(channel, frames[channel], errors[channel] || channels[channel] || state.textContent);
    }
    if (get('sn-details').open) get('sn-info').textContent = JSON.stringify(snapshot, null, 2);
  }

  async function poll() {
    let snapshot = null;
    try {
      const response = await fetch('/api/scrub-nurse/streams', {
        cache: 'no-store', signal: AbortSignal.timeout(1000)
      });
      if (response.ok) snapshot = await response.json();
    } catch { /* Clear both previews when the backend cannot be reached. */ }
    if (closed) return;
    render(snapshot);
    timer = setTimeout(poll, Object.keys(snapshot?.frames || {}).length ? 100 : 500);
  }
  window.addEventListener('pagehide', () => { closed = true; clearTimeout(timer); });
  poll();
})();
