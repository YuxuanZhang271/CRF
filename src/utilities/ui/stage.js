// Shared surgical-stage presentation for the dashboard and passive live view.
function renderSurgicalStage(camera) {
  const scopeEnabled = camera.scope_enabled !== false;
  const full = scopeEnabled && camera.mode === 'full';
  const stage = camera.stage || {status: 'inactive', phases: [], top3: []};
  const panel = document.getElementById('surgical-stage');
  panel.dataset.inactive = String(!full);
  document.getElementById('stage-content').setAttribute('aria-disabled', String(!full));
  const top = full ? stage.top3 || [] : [];
  const active = top[0]?.id ?? null;
  const status = document.getElementById('stage-status');
  status.hidden = active !== null;
  status.textContent = !scopeEnabled ? 'SCOPE is disabled for this session.' :
    !full ? 'Inactive in Test mode' : stage.error ||
    (stage.status === 'loading' ? 'Loading stage model…' : 'Waiting for a fresh stage prediction…');
  status.dataset.level = full && stage.error ? 'error' : 'info';
  const percent = value => value > 0 && value < .01 ? '<1%' : `${Math.round(value * 100)}%`;
  const elapsed = active !== null && Number.isFinite(stage.phase_elapsed_s) ? Math.max(0, stage.phase_elapsed_s) : null;
  const rail = document.getElementById('stage-rail');
  if (rail.classList.contains('phase-timeline')) {
    document.getElementById('stage-content').hidden = !full || !stage.phases?.length;
    renderPhaseTimeline(rail, stage.phases || [], top, elapsed, percent, stage.phase_elapsed_frames);
    return;
  }
  // Keep the waterline mounted across polls so the wave animation stays continuous.
  const phases = stage.phases || [];
  while (rail.children.length > phases.length) rail.lastElementChild.remove();
  for (const [position, phase] of phases.entries()) {
    let item = rail.children[position];
    if (!item) {
      item = document.createElement('li');
      item.innerHTML = `
        <span class="stage-index">
          <span class="stage-number"></span>
          <span class="stage-time-track" role="progressbar" aria-valuemin="0"><span></span></span>
        </span>
        <div class="stage-box">
          <span class="stage-name"></span>
          <span class="stage-score"></span>
          <span class="stage-box-confidence" aria-hidden="true"></span>
          <span class="stage-elapsed"></span>
        </div>`;
      rail.appendChild(item);
    }
    const passed = active !== null && phase.id < active;
    const current = phase.id === active;
    item.dataset.passed = String(passed);
    if (current) item.setAttribute('aria-current', 'step');
    else item.removeAttribute('aria-current');
    item.querySelector('.stage-number').textContent = phase.id;

    const duration = phase.duration_s;
    const hasDuration = Number.isFinite(duration) && duration > 0;
    const timed = current && hasDuration && elapsed !== null;
    const track = item.querySelector('.stage-time-track');
    track.hidden = !passed && !timed;
    track.toggleAttribute('data-wave', timed && elapsed > 0 && elapsed < duration);
    if (!track.hidden) {
      const max = passed ? 100 : duration;
      const value = passed ? 100 : Math.min(duration, elapsed);
      track.firstElementChild.style.height = `${value / max * 100}%`;
      track.setAttribute('aria-label', phase.name);
      track.setAttribute('aria-valuemax', String(max));
      track.setAttribute('aria-valuenow', String(value));
      track.setAttribute('aria-valuetext', passed ? 'Earlier than the current recognized stage' :
        `${Math.floor(elapsed)} seconds elapsed / ${duration} seconds statistical duration`);
    }

    const box = item.querySelector('.stage-box');
    box.title = hasDuration ? `Statistical duration: ${duration} s` : '';
    box.querySelector('.stage-name').textContent = phase.name;
    const prediction = top.find(value => value.id === phase.id);
    box.querySelector('.stage-score').textContent = prediction ? percent(prediction.prob) : '—';
    box.dataset.predicted = String(Boolean(prediction));
    box.querySelector('.stage-box-confidence').style.width = prediction
      ? `${Math.max(0, Math.min(100, prediction.prob * 100))}%` : '0%';
    const timing = box.querySelector('.stage-elapsed');
    timing.hidden = !current;
    if (current) {
      timing.textContent = elapsed === null ? 'Waiting for timing…' : hasDuration ?
        `${Math.floor(elapsed)} / ${duration} s` : `${Math.floor(elapsed)} s elapsed`;
    }
  }
  document.getElementById('stage-context').textContent = active === null ?
    'Elapsed / statistical duration (seconds).' : 'Elapsed / statistical duration (seconds). Timer resets on stage changes.';
}

// The dashboard separates probability (water level) from elapsed time (connector).
function renderPhaseTimeline(rail, phases, top, elapsed, percent, frames) {
  const active = top[0]?.id;
  const context = document.getElementById('stage-context');
  context.hidden = active == null;
  while (rail.children.length > phases.length) rail.lastElementChild.remove();
  for (const [position, phase] of phases.entries()) {
    let item = rail.children[position];
    if (!item) {
      item = document.createElement('li');
      item.tabIndex = 0;
      item.innerHTML = `
        <span class="stage-index">
          <span class="stage-number"></span>
          <span class="phase-probability" aria-hidden="true"><span></span></span>
        </span>
        <span class="stage-name"></span>
        <span class="stage-score"></span>
        <span class="phase-link" aria-hidden="true"></span>`;
      rail.appendChild(item);
    }
    const current = phase.id === active;
    if (current) item.setAttribute('aria-current', 'step');
    else item.removeAttribute('aria-current');
    const probability = active == null ? null : phase.prob ?? top.find(p => p.id === phase.id)?.prob;
    const level = Number.isFinite(probability) ? Math.max(0, Math.min(1, probability)) : null;
    const score = level === null ? '—' : percent(level);
    const tide = item.querySelector('.phase-probability');
    tide.firstElementChild.style.height = `${(level ?? 0) * 100}%`;
    tide.toggleAttribute('data-wave', level > 0 && level < 1);
    item.querySelector('.stage-number').textContent = phase.id;
    item.querySelector('.stage-name').textContent = phase.name;
    item.querySelector('.stage-score').textContent = score;
    item.setAttribute('aria-label', `Phase ${phase.id}, ${phase.name}, ${score}`);

    const duration = phase.duration_s;
    const timed = current && elapsed !== null && duration > 0;
    const progress = phase.id < active ? 1 : timed ? Math.min(1, elapsed / duration) : 0;
    item.style.setProperty('--progress', `${progress * 100}%`);
    if (current) {
      const metrics = [score];
      if (Number.isInteger(frames)) metrics.push(`${frames.toLocaleString('en-US')} fr`);
      if (timed) metrics.push(`${Math.floor(elapsed)}/${Math.round(duration)} s`);
      context.querySelector('.phase-current').textContent = phase.name;
      context.querySelector('.phase-metrics').textContent = metrics.join(' · ');
    }
  }
}
