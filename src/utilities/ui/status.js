// Shared display-only status labels; no control requests or browser ownership.
// Dashboard indices follow TASKS.md. The local executor still owns IDs 0–16.
function dashboardIndex(id) {
  if (id === 12) return 1;
  return id > 0 && id < 12 ? id + 1 : id;
}

function systemStatus(s, {sessionStopped = false, stopping = false, interrupting = false, currentTask = s.task} = {}) {
  const chips = {};
  const setStatusChip = (id, label, tone = '') => { chips[id] = {label, tone}; };
  const flex = s.flex_hardware;
  const armFault = s.arm_enabled && !s.stopping && (s.motion_fault || s.kinematics_ready === false);
  const armConnected = s.relay_connected && s.joints_received;
  const flexFault = flex?.fault || flex?.setup_encoder_mismatch;
  if (s.arm_enabled === false) setStatusChip('arm-status', 'Disabled');
  else if (armFault) setStatusChip('arm-status', 'Error', 'error');
  else if (armConnected) setStatusChip('arm-status', 'Connected', 'ok');
  else setStatusChip('arm-status', 'Disconnected', 'warning');

  if (flexFault) setStatusChip('flex-connection', 'Error', 'error');
  else if (flex?.connected && flex.simulated) setStatusChip('flex-connection', 'Simulated', 'warning');
  else if (flex?.connected) setStatusChip('flex-connection', 'Connected', 'ok');
  else if (flex?.driver_online) setStatusChip('flex-connection', 'Connecting', 'warning');
  else if (!flex && s.arm_enabled !== undefined) {
    setStatusChip('flex-connection', s.arm_enabled ? 'Modeled' : 'Disabled');
  } else setStatusChip('flex-connection', 'Disconnected', 'warning');

  const armStill = s.arm_enabled === false || (armConnected && !armFault && s.arm_moving === false);
  const flexStill = !flex || (flex.connected && !flexFault && flex.moving === false);
  if (sessionStopped) setStatusChip('motion-status', 'Stopped', 'ok');
  else if (stopping || s.stopping || interrupting || s.interrupting) setStatusChip('motion-status', 'Stopping', 'warning');
  else if (s.freedrive_transition) setStatusChip('motion-status', 'Changing Freedrive', 'warning');
  else if (s.freedrive_active) setStatusChip('motion-status', 'Freedrive', 'active');
  else if ([5, 6, 7, 8].includes(currentTask?.id) && flex?.tracking) setStatusChip('motion-status', 'Looking', 'active');
  else if (flex?.tracking || s.tracking) setStatusChip('motion-status', 'Tracking', 'tracking');
  else if (s.arm_moving === true || flex?.moving === true) setStatusChip('motion-status', 'Moving', 'active');
  else if ((s.arm_enabled || flex) && armStill && flexStill) setStatusChip('motion-status', 'Standstill', 'ok');
  else setStatusChip('motion-status', 'Unavailable');
  return chips;
}

function taskStatus(task) {
  if (!task || !Number.isInteger(task.id) || !Number.isInteger(task.revision)) {
    return {label: 'Unavailable', tone: 'warning', title: 'Task status unavailable.'};
  }
  const index = dashboardIndex(task.id);
  const phase = task.error ? 'Error' : ({idle: 'Ready', starting: 'Starting', running: 'Running', limited: 'Limited', error: 'Error'}[task.phase] || (task.id ? 'Running' : 'Ready'));
  return {phase, label: task.id ? `${index} · ${phase}` : phase,
    tone: task.error ? 'error' : task.phase === 'limited' ? 'warning' : 'ok',
    title: `${index} · ${task.name} · ${phase}`};
}

function speechStatus(state) {
  const label = state.disabled || state.phase === 'disabled' ? 'Disabled' :
    state.error ? 'Error' : ({idle: 'Loading', loading: 'Loading', ready: 'Ready',
    listening: 'Listening', closed: 'Closed', unavailable: 'Unavailable'}[state.phase] || 'Unavailable');
  return {label, tone: state.disabled || state.phase === 'disabled' ? 'muted' :
    state.error ? 'error' : label === 'Loading' ? 'warning' : 'ok',
    title: `${label} · Task triggering ${state.enabled ? 'enabled' : 'disabled'}`};
}

function renderChip(id, {label, tone = '', title = label}) {
  const node = document.getElementById(id);
  const value = node.querySelector('dd');
  if (value.textContent !== label) value.textContent = label;
  if (node.dataset.tone !== tone) node.dataset.tone = tone;
  if (node.title !== title) node.title = title;
}

function renderFlexStatus(state, options) {
  if (state) {
    for (const [id, chip] of Object.entries(systemStatus(state, options))) renderChip(id, chip);
  } else {
    for (const id of ['arm-status', 'flex-connection', 'motion-status']) {
      renderChip(id, {label: 'Unavailable', tone: 'warning', title: 'Live system state unavailable.'});
    }
  }
}

function scopeStatus(camera) {
  if (!camera) return {label: 'Unavailable', tone: 'warning'};
  const label = camera.scope_enabled === false ? 'Disabled' : camera.error || camera.detection_error ? 'Error' :
    ({ready: 'Ready', loading: 'Loading', error: 'Error'})[camera.vision_status] || 'Unavailable';
  return {label, tone: label === 'Error' ? 'error' : label === 'Ready' ? 'ok' : ''};
}

// Socket reports observer connections only. Data freshness and MQTT have their own indicators.
function socketStatus(snapshot) {
  const channels = snapshot?.channels;
  if (!channels) return {label: 'Unavailable', tone: 'warning', online: 0, title: 'Stream status unavailable'};
  const states = Object.values(channels);
  const total = states.length;
  if (!total) return {label: 'Disabled', online: 0, title: 'Scrub-Nurse streaming is disabled'};
  const online = states.filter(value => value === 'Connected').length;
  const details = Object.entries(channels).map(([name, state]) =>
    name + ' · ' + (snapshot.errors?.[name] || state));
  const title = [`${online}/${total} WebSocket channels connected`, ...details].join('\n');
  const chip = (label, tone) => ({label, tone, title, online});
  if (online === total) return chip('Connected', 'ok');
  if (online) return chip(`Partial ${online}/${total}`, 'warning');
  if (states.includes('Token required')) return chip('Token required', 'error');
  if (states.includes('Disconnected')) return chip('Retrying', 'error');
  if (!snapshot.endpoint && states.includes('Discovering')) return chip('Discovering', 'warning');
  return chip('Connecting', 'active');
}

function renderScrubStatus(state, samples) {
  const online = state?.connection === 'Online';
  const warning = state?.connection === 'Error' || state?.connection === 'Offline';
  const detail = state?.reason || (online ? `Gateway heartbeat ${state.heartbeat_age_s}s ago` : 'Waiting for Scrub Nurse');
  renderChip('comm-status', {label: state?.connection || 'Unavailable', title: detail,
    tone: online ? 'ok' : warning ? 'error' : 'warning'});
  const arm = samples?.['robot.state'];
  const feedback = arm?.data?.source?.kind === 'simulator' ? 'Simulation' : arm?.stale ? 'STALE' : arm?.body.status;
  const notReady = online && state.task?.code === 'NOT_READY';
  renderChip('scrub-arm', {label: notReady ? 'Not ready' : feedback || 'Unknown',
    tone: notReady || (feedback && feedback !== 'OK') ? 'warning' : ''});
  const motion = online && state.task_busy ? state.task?.state : null;
  renderChip('scrub-motion', {label: motion || '—', tone: motion === 'UNKNOWN' ? 'warning' : motion ? 'active' : ''});
  return {detail, feedback};
}
