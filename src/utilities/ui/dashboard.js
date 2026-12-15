const dashboardFrame = document.getElementById('dashboard-frame');
const viewButtons = document.querySelectorAll('button[data-view]');
for (const button of viewButtons) {
  button.addEventListener('click', () => {
    if (dashboardFrame.dataset.view === button.dataset.view) return;
    releaseKeys();
    stopZoom();
    dashboardFrame.dataset.view = button.dataset.view;
    for (const item of viewButtons) item.setAttribute('aria-pressed', String(item === button));
  });
}

const consoleOutput = document.getElementById('console-output');
const reportedStatus = new Map();
let recordingActive = false;
let recordingPending = false;
const consoleRequests = new Set();
let consoleForwardFailed = false;
let stateFeedReady = false;
let recordingClock = null;
let recordingReady = false;
let scopeVisionEnabled = false;
let robotAvailable = false;
let currentTask = null;
let taskPending = false;
let interruptGeneration = 0;
let remoteBusy = false;
const taskButtons = new Map();
let freedriveActive = false;
let freedriveBusy = false;
let freedrivePending = false;
let freedriveOwned = false;
let freedriveWanted = false;
const freedriveLease = `${Date.now()}-${Math.random().toString(36).slice(2)}`;

const scrubTool = document.getElementById('scrub-tool');
const scrubButtons = document.querySelectorAll('[data-scrub]');
let scrubState = null;
let scrubPending = false;
let submittedRevision = null;

function lockScrub() {
  const blocked = manualControlsLocked() || freedriveBusy || freedrivePending || scrubPending ||
    scrubState?.connection !== 'Online' || scrubState.busy || submittedRevision === scrubState.revision;
  scrubTool.disabled = blocked;
  for (const button of scrubButtons) {
    button.disabled = blocked || (button.dataset.scrub !== '1' && !scrubTool.value);
    const active = scrubState?.task_busy && Number(button.dataset.scrub) === scrubState.task?.index;
    button.setAttribute('aria-pressed', String(Boolean(active)));
  }
}

let streamSamples = {};
const previewKeys = {};
function streamPreview(channel, frame, status) {
  const image = document.getElementById('sn-' + channel);
  const label = document.getElementById('sn-' + channel + '-status');
  if (!frame) {
    previewKeys[channel] = null;
    image.onload = image.onerror = null;
    image.hidden = true;
    image.removeAttribute('src');
    label.textContent = status === 'Connected' ? 'Waiting for frames' : status || 'Stream disabled';
    return;
  }
  if (previewKeys[channel] === frame.timestampNs || !image.complete) return;
  previewKeys[channel] = frame.timestampNs;
  image.onload = () => {
    if (previewKeys[channel] !== frame.timestampNs) return;
    image.hidden = false;
    label.textContent = (frame.simulated ? 'SIM · ' : '') + frame.width + '×' + frame.height +
      ' · #' + frame.sequenceId + (channel === 'depth' ? (frame.aligned === false ? ' · Raw' : ' · Aligned') + ' · 0–2 m' : '');
  };
  image.onerror = () => { image.hidden = true; label.textContent = 'Frame unavailable'; };
  image.src = '/api/scrub-nurse/' + channel + '?stamp=' + frame.timestampNs;
}

async function pollStreams() {
  let snapshot = {};
  try {
    const response = await fetch('/api/scrub-nurse/streams', {signal: AbortSignal.timeout(1000)});
    if (response.ok) snapshot = await response.json();
  } catch { /* Clear expired readings independently of the control poll. */ }
  streamSamples = snapshot.telemetry || {};
  renderScrubTelemetry(streamSamples);
  const channels = snapshot.channels || {};
  for (const channel of ['rgb', 'depth']) {
    streamPreview(channel, snapshot.frames?.[channel], snapshot.errors?.[channel] || channels[channel]);
  }
  const summary = document.getElementById('sn-stream-summary');
  const simulated = Object.values(streamSamples).some(s => s.data.source.kind === 'simulator');
  const online = Object.values(channels).filter(value => value === 'Connected').length;
  summary.textContent = (simulated ? 'SIM · ' : '') + (online + '/5 streams');
  const details = document.getElementById('sn-stream-details');
  if (details.open) {
    const live = (key) => streamSamples[key]?.stale ? null : streamSamples[key]?.body;
    const grasp = live('perception.grasp');
    const camera = live('camera.status');
    const metrics = live('system.performance');
    const handoff = live('perception.handoff');
    const scaling = live('robot.status')?.speedScaling;
    const number = (v, suffix) => Number.isFinite(v) ? v.toFixed(1) + suffix : '—';
    const values = [
      ...(snapshot.endpoint ? [['Observer', snapshot.endpoint.host + ' · TCP ' + snapshot.endpoint.port]] : []),
      ...Object.entries(snapshot.errors || {}),
      ['Camera', number(camera?.fps, ' fps')], ['RGB-D offset', number(camera?.syncMs, ' ms')],
      ['Replaced pairs', camera?.dropped ?? '—'], ['Encode', number(camera?.encodeMs, ' ms')],
      ['Inference', number(metrics?.inferenceMs, ' ms')], ['Speed scaling', number(scaling == null ? null : scaling * 100, '%')],
      ['Last grasp depth', number(grasp?.depthM == null ? null : grasp.depthM * 1000, ' mm')],
      ['Handoff region', handoff ? (handoff.inRegion ? 'Inside' : 'Outside') : '—']
    ];
    document.getElementById('sn-stream-metrics').textContent = values.map(([k,v]) => k + '  ' + v).join('\n');
    document.getElementById('sn-stream-info').textContent = JSON.stringify(
      {channels, frames: snapshot.frames, samples: streamSamples}, null, 2);
  }
  if (!sessionStopped) setTimeout(pollStreams, online ? 50 : 1000);
}

function renderScrubTelemetry(samples = {}) {
  const arm = samples['robot.state'];
  const grip = samples['robot.gripper'];
  const tools = samples['perception.instrument'];
  const hand = samples['perception.hand'];
  function show(id, value) {
    const field = document.getElementById('sn-' + id);
    const label = String(value ?? '—');
    if (field.textContent !== label) field.textContent = label;
    field.title = label;
  }
  const age = sample => sample ? sample.age_s.toFixed(2) + ' s' : null;
  const number = (v, unit) => Number.isFinite(v) ? v.toFixed(3) + unit : null;
  const point = pose => pose.positionM.map(v => v.toFixed(3)).join(', ') + ' m';
  const status = arm?.stale ? 'STALE' : arm?.body.status;
  const joints = !arm?.stale && status !== 'NO_FEEDBACK' ? arm?.body : null;
  const simulated = arm?.data?.source?.kind === 'simulator';
  show('feedback', simulated ? 'SIM · ' + status : status || 'No telemetry');
  for (let i = 0; i < 6; i++) {
    show('pos-' + i, number(joints?.positionRad[i], ' rad'));
    show('vel-' + i, number(joints?.velocityRadS[i], ' rad/s'));
  }
  show('grip', grip?.body.command);
  show('ack', grip?.body.state);
  show('grip-age', age(grip));
  show('age', age(arm));
  show('tcp', joints?.tcp ? point(joints.tcp) + ' · ' + joints.tcp.frameId : null);
  show('gaps', arm ? arm.data.source.sourceSequence + ' / ' + arm.gaps : null);

  const counts = tools?.body.counts;
  show('tools', counts ? Object.entries(counts).map(([name, n]) =>
    name.replaceAll('_', ' ') + ' × ' + n).join(', ') || 'None' : null);
  show('detection', tools?.body.status);
  show('tools-age', age(tools));
  show('camera', tools?.data.frameId);
  show('hand', hand?.stale ? 'STALE' : hand ? (hand.body.visible ? 'Visible' : 'Not visible') : null);
  show('pose', !hand?.stale && hand?.body.visible && hand.body.pose ? point(hand.body.pose) : null);
  show('phase', hand?.stale ? null : hand?.body.phase);
  show('hand-age', age(hand));
  return simulated ? 'Simulation' : status;
}

function renderScrub(state) {
  scrubState = state;
  const online = state?.connection === 'Online';
  const task = state?.task;
  document.getElementById('broker-status').textContent = state?.broker_connected ? 'Connected' : state?.connection || '—';
  document.getElementById('heartbeat-age').textContent = Number.isFinite(state?.heartbeat_age_s)
    ? `${state.heartbeat_age_s.toFixed(1)} s` : '—';
  document.getElementById('task-duration').textContent = Number.isFinite(task?.duration_s)
    ? `${task.duration_s.toFixed(1)} s` : '—';
  document.getElementById('event-gaps').textContent = state?.event_gaps ?? '—';
  const warning = state?.connection === 'Error' || state?.connection === 'Offline';
  const detail = state?.reason || (online ? `Gateway heartbeat ${state.heartbeat_age_s}s ago` : 'Waiting for Scrub Nurse');
  setStatusChip('comm-status', state?.connection || 'Unavailable', online ? 'ok' : warning ? 'error' : 'warning');
  document.getElementById('comm-status').title = detail;
  const feedback = renderScrubTelemetry(state?.telemetry || streamSamples);
  setStatusChip('scrub-arm', online && task?.code === 'NOT_READY' ? 'Not ready' : feedback || 'Unknown',
    feedback && feedback !== 'OK' ? 'warning' : '');
  const motion = online && state.task_busy ? task?.state : null;
  setStatusChip('scrub-motion', motion || '—', motion === 'UNKNOWN' ? 'warning' : motion ? 'active' : '');
  const stop = state?.stop;
  const stopLine = document.getElementById('scrub-stop');
  if (!state && !stopLine.hidden) {
    stopLine.dataset.level = 'warning';
    stopLine.textContent = 'Remote STOP status unavailable. Verify the remote robot.';
  } else {
    stopLine.hidden = !stop;
  }
  if (stop) {
    const pending = ['QUEUED', 'PENDING', 'ACCEPTED', 'RUNNING'].includes(stop.state);
    stopLine.dataset.level = pending ? 'warning' : stop.state === 'SUCCEEDED' ? 'success' : 'error';
    stopLine.textContent = stop.state === 'SUCCEEDED' ? 'Remote STOP acknowledged by controller.' :
      ['Remote STOP unconfirmed', stop.state, stop.message].filter(Boolean).join(' · ');
  }
  const result = document.getElementById('scrub-result');
  result.dataset.level = '';
  if (!task) {
    result.textContent = online ? 'Gateway online · ' + (feedback || 'Arm feedback unavailable') : detail;
  } else {
    const step = task.index !== 18 ? '' : task.step === 1 ? 'Grab 1/2' : 'Deliver 2/2';
    const outcome = {RELEASED:'Released', ARRIVED_HOLDING:'Still holding',
      ARRIVED_NO_RELEASE:'Test arrival, no release'}[task.outcome];
    const held = task.step === 2 && ['FAILED','REJECTED','UNKNOWN','CANCELED'].includes(task.state);
    result.textContent = [task.index, task.target, step, task.state, outcome,
      task.code !== 'OK' && task.code, task.message, held && 'Check held instrument',
      !online && detail].filter(Boolean).join(' · ');
    result.dataset.level = state.task_busy ? 'warning' : task.state === 'SUCCEEDED' ? 'success' : 'error';
  }
  lockScrub();
}

async function submitScrub(button) {
  lockScrub();
  if (button.disabled) return;
  const index = Number(button.dataset.scrub);
  const revision = scrubState.revision;
  const target = index === 1 ? null : scrubTool.value;
  scrubPending = true;
  submittedRevision = revision;
  lockScrub();
  try {
    const response = await fetch('/api/scrub-nurse/task', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({index, target, revision}), signal:AbortSignal.timeout(4000)
    });
    const result = await response.json();
    if (!response.ok || !result.ok) {
      submittedRevision = null;
      writeOutput('Scrub Nurse', result.error || 'Request rejected', 'error', false);
    }
  } catch {
    writeOutput('Scrub Nurse', 'Request unconfirmed. Check remote state before retrying.', 'error', false);
  } finally {
    scrubPending = false;
    lockScrub();
  }
}

scrubTool.addEventListener('change', lockScrub);
for (const button of scrubButtons) button.addEventListener('click', () => submitScrub(button));

function manualControlsLocked() {
  return !stateFeedReady || taskPending || currentTask?.id !== 0 || Boolean(currentTask?.error) ||
    remoteBusy || interrupting || stopping || sessionStopped;
}

function applyTaskLock() {
  lockScrub();
  const locked = manualControlsLocked();
  if (locked || freedriveBusy || freedrivePending) {
    document.querySelectorAll('.control-panel :is(button, input, select)').forEach(control => {
      if (control.id !== 'arm-freedrive' || locked) control.disabled = true;
    });
  }
  if (locked || freedrivePending) document.getElementById('arm-freedrive').disabled = true;
  document.getElementById('stop').disabled = locked;
  recordButton.disabled = locked || recordingPending || !recordingReady;
  document.getElementById('interrupt').disabled = interrupting || stopping || sessionStopped;
  const taskLocked = !stateFeedReady || !currentTask || taskPending || remoteBusy || interrupting ||
    stopping || sessionStopped || Boolean(currentTask.error) || freedriveBusy || freedrivePending;
  const tracking = document.getElementById('tracking');
  if (taskLocked || !scopeVisionEnabled || categoryPending) tracking.disabled = true;
  taskButtons.forEach((button, id) => {
    button.disabled = taskLocked || (!robotAvailable && ![3, 4].includes(id)) ||
      (id === 16 && tracking.disabled);
  });
}

function renderTask(task) {
  if (!task || !Number.isInteger(task.id) || !Number.isInteger(task.revision)) {
    stopTaskZoom();
    currentTask = null;
    setStatusChip('task-status', 'Unavailable', 'warning');
    return;
  }
  if (currentTask && task.revision < currentTask.revision) return;
  if ((!currentTask || [3, 4].includes(task.id) || [3, 4].includes(currentTask?.id)) && Number.isFinite(task.zoom)) {
    syncTaskZoom(task, !taskPending && !interrupting && !stopping && !sessionStopped);
  }
  if (task.id !== 0 && currentTask?.id !== task.id) releaseKeys();
  currentTask = task;
  const {label, tone, title} = taskStatus(task);
  setStatusChip('task-status', label, tone);
  taskButtons.forEach((button, id) => {
    const active = id === task.id;
    button.setAttribute('aria-pressed', String(active));
    button.title = `Execute FlexEndo task ${dashboardIndex(id)}: ${button.dataset.label}`;
  });
  const level = task.error ? 'error' : task.phase === 'limited' ? 'warning' : 'info';
  const detail = task.error ? `${task.error} Use INTERRUPT to retry stopping.` :
    task.message || (task.id ? 'Running; manual controls locked.' : 'Manual controls available when devices are ready.');
  document.getElementById('task-status').title = title;
  reportStatus('task-state', 'TASK', `${dashboardIndex(task.id)} · ${task.name} · ${detail}`, level, false);
}

async function selectTask(id) {
  if (taskPending || !stateFeedReady || remoteBusy || interrupting || stopping || sessionStopped || currentTask?.error || freedriveBusy || freedrivePending) return;
  if (currentTask?.id === id) return;
  stopZoom();
  stopTaskZoom();
  const generation = interruptGeneration;
  taskPending = true;
  releaseKeys();
  applyTaskLock();
  try {
    await keyRequest;
    // An interrupt can arrive while a pointer release is still in flight.
    if (generation !== interruptGeneration || !stateFeedReady || remoteBusy || stopping || sessionStopped) return;
    const response = await fetch('/api/task', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id, zoom: cameraZoom}),
      signal: AbortSignal.timeout(5000)
    });
    const result = await response.json();
    if (result.task) renderTask(result.task);
    if (!response.ok || !result.ok) throw new Error(result.error || 'Task request failed.');
  } catch (error) {
    // A timed-out request may still have reached the server. Wait for fresh state.
    stateFeedReady = false;
    releaseKeys();
    writeOutput('TASK', error.message, 'error');
  } finally {
    taskPending = false;
    applyTaskLock();
  }
}

function renderTaskButtons(tasks) {
  const options = document.getElementById('task-options');
  const shortLabel = {1:'Fwd', 2:'Back', 9:'Turn left', 10:'Turn right', 11:'Bird-eye', 16:'Track'};
  options.replaceChildren();
  taskButtons.clear();
  for (const {id, label} of tasks) {
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.label = label;
    button.setAttribute('aria-pressed', 'false');
    const index = document.createElement('span');
    index.textContent = dashboardIndex(id);
    button.append(index, shortLabel[id] || label);
    button.dataset.task = id;
    button.disabled = true;
    button.addEventListener('click', () => {
      if (id === 16) document.getElementById('tracking').click();
      else selectTask(id);
    });
    taskButtons.set(id, button);
    options.appendChild(button);
  }
}

function writeOutput(source, message, level = 'info', record = true) {
  const atEnd = consoleOutput.scrollHeight - consoleOutput.scrollTop - consoleOutput.clientHeight < 12;
  const line = document.createElement('div');
  line.className = 'console-line';
  line.dataset.level = level;
  const stamp = document.createElement('span');
  stamp.className = 'log-source';
  stamp.dataset.source = source;
  stamp.textContent = source;
  line.append(new Date().toLocaleTimeString('en-GB') + ' ', stamp, ' · ' + message);
  consoleOutput.append(line);
  if (consoleOutput.childElementCount > 120) consoleOutput.firstElementChild.remove();
  if (atEnd) consoleOutput.scrollTop = consoleOutput.scrollHeight;
  if (record) {
    const request = fetch('/api/recording/console', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({source, message: message.slice(0, 3000), level,
                            client_timestamp: new Date().toISOString()}),
      signal: AbortSignal.timeout(2000)
    }).then(response => {
      if (!response.ok) throw new Error('Console forwarding failed.');
      consoleForwardFailed = false;
    }).catch(() => {
      if (!consoleForwardFailed) {
        consoleForwardFailed = true;
        writeOutput('RECORD', 'A dashboard console message could not be recorded.', 'error', false);
      }
    });
    consoleRequests.add(request);
    request.finally(() => consoleRequests.delete(request));
  }
}

const recordButton = document.getElementById('record');
function renderRecording(state) {
  recordingReady = true;
  recordingActive = state.active;
  document.getElementById('record-indicator').dataset.recording = String(recordingActive);
  recordButton.setAttribute('aria-pressed', String(recordingActive));
  recordButton.textContent = recordingActive ? 'STOP REC' : 'RECORD';
  recordButton.title = recordingActive ? 'Stop recording' : 'Start recording';
  recordButton.disabled = recordingPending || manualControlsLocked();
  const label = document.getElementById('recording-status');
  recordingClock = {at: performance.now(), state};
  const dropped = Object.values(state.dropped || {}).reduce((a, b) => a + b, 0);
  label.textContent = state.error ? `Recording error: ${state.error}` :
    `${recordingActive ? 'Recording' : state.session ? 'Saved' : 'Ready to record'}${dropped ? ` · ${dropped} dropped records` : ''}`;
  label.title = state.session || '';
  updateRecordingClock();
  reportStatus('recording-error', 'RECORD', state.error || '', 'error');
  reportStatus('recording-drops', 'RECORD', dropped ? `${dropped} records dropped; disk writer could not keep up.` : '', 'error');
}

function updateRecordingClock() {
  if (!recordingClock) return;
  const {state, at} = recordingClock;
  if (state.error || !state.session) return;
  const elapsed = (state.elapsed_s || 0) + (state.active ? (performance.now() - at) / 1000 : 0);
  const duration = state.segment_seconds || 300;
  const slice = Math.floor(elapsed / duration);
  const seconds = Math.floor(elapsed % duration);
  const timer = `${Math.floor(seconds / 60).toString().padStart(2, '0')}:${(seconds % 60).toString().padStart(2, '0')}`;
  const drops = Object.values(state.dropped || {}).reduce((a, b) => a + b, 0);
  document.getElementById('recording-status').textContent =
    `${state.active ? 'Recording' : 'Saved'} · Slice ${String(slice).padStart(5, '0')} · ${timer}${drops ? ` · ${drops} dropped records` : ''}`;
}
setInterval(updateRecordingClock, 200);

recordButton.addEventListener('click', async () => {
  if (recordingPending || manualControlsLocked()) return;
  recordingPending = true;
  recordButton.disabled = true;
  try {
    const current = await fetch('/api/recording', {signal: AbortSignal.timeout(3000)});
    if (!current.ok) throw new Error('Recording status unavailable.');
    const state = await current.json();
    renderRecording(state);
    if (state.active) {
      releaseKeys();
      if (!window.confirm('Stop recording and save the session?')) return;
      await Promise.allSettled([...consoleRequests]);
    }
    const response = await fetch(`/api/recording/${state.active ? 'stop' : 'start'}`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(state.active ? {confirmed: true} : {}),
      signal: AbortSignal.timeout(8000)
    });
    const result = await response.json();
    if (!response.ok || !result.ok) throw new Error(result.error || 'Recording request failed.');
    renderRecording(result);
    writeOutput('RECORD', `${result.active ? 'Recording started' : 'Recording saved'}: ${result.session}`, 'success');
  } catch (error) {
    writeOutput('RECORD', error.message, 'error');
  } finally {
    recordingPending = false;
    recordButton.disabled = manualControlsLocked();
  }
});

async function pollRecording() {
  try {
    const response = await fetch('/api/recording', {signal: AbortSignal.timeout(3000)});
    if (!response.ok) throw new Error('Recording status unavailable.');
    const state = await response.json();
    if (!sessionStopped && !recordingPending) renderRecording(state);
  } catch (error) {
    if (!stopping && !sessionStopped) {
      recordingReady = false;
      recordingClock = null;
      document.getElementById('record-indicator').dataset.recording = 'false';
      document.getElementById('recording-status').textContent = error.message;
      recordButton.disabled = true;
    }
  }
  if (!sessionStopped) setTimeout(pollRecording, 1000);
}

function reportStatus(key, source, message, level, forward = true) {
  if (reportedStatus.get(key) === message) return;
  reportedStatus.set(key, message);
  if (message) writeOutput(source, message, level, forward);
}

async function post(path, body = {}, quiet = false) {
  const release = path === '/api/key' && body.down === false;
  if (!['/api/cmd/interrupt', '/api/cmd/stop'].includes(path) && !release && manualControlsLocked()) return false;
  const timeout = path === '/api/cmd/stop' ? 12000 : ['/api/cmd/interrupt', '/api/cmd/freedrive'].includes(path) ? 4000 : 1000;
  try {
    const response = await fetch(path, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(timeout)
    });
    const result = await response.json();
    if (!response.ok || !result.ok) throw new Error(result.error || 'Command refused');
    if (path === '/api/cmd/interrupt') {
      if (result.pending) remoteBusy = true;
      if (result.task) renderTask(result.task);
    }
    return true;
  } catch (e) {
    if (!quiet && !(path === '/api/cmd/freedrive' && !freedriveWanted)) writeOutput('CMD', e.message, 'error');
    return false;
  }
}

const held = new Map();
let keyRequest = Promise.resolve();
let interrupting = false;
let stopping = false;
let sessionStopped = false;

async function toggleFreedrive() {
  if (freedrivePending || manualControlsLocked()) return;
  const enabled = !freedriveActive;
  freedriveWanted = enabled;
  freedrivePending = true;
  releaseKeys();
  applyTaskLock();
  try {
    await keyRequest;
    if (enabled && !freedriveWanted) return;
    const accepted = await post('/api/cmd/freedrive', {enabled, lease: freedriveLease});
    freedriveOwned = accepted && enabled && freedriveWanted;
    if (!accepted) freedriveWanted = false;
    // Recheck state before enabling any controls after the mode change.
    stateFeedReady = false;
  } finally {
    freedrivePending = false;
    applyTaskLock();
  }
}

function releaseFreedrive() {
  if (!freedriveOwned && !freedriveWanted) return;
  freedriveOwned = freedriveWanted = false;
  fetch('/api/cmd/freedrive', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({enabled: false}), keepalive: true
  }).catch(() => {}); // The relay also expires the lease if this cannot arrive.
}

function sendKey(key, down, pointerId) {
  keyRequest = keyRequest.then(() => {
    if (!down || held.get(key) === pointerId) {
      return post('/api/key', {key, down}, !down);
    }
  });
}

document.querySelectorAll('button[data-key]').forEach(btn => {
  const key = btn.dataset.key;
  btn.addEventListener('pointerdown', e => {
    if (e.button !== 0 || btn.disabled || !stateFeedReady || held.has(key) || interrupting || stopping) return;
    e.preventDefault();
    btn.setPointerCapture(e.pointerId);
    held.set(key, e.pointerId);
    btn.dataset.held = 'true';
    sendKey(key, true, e.pointerId);
  });
  const release = e => {
    if (held.get(key) !== e.pointerId) return;
    held.delete(key);
    delete btn.dataset.held;
    sendKey(key, false);
  };
  btn.addEventListener('pointerup', release);
  btn.addEventListener('pointercancel', release);
  btn.addEventListener('lostpointercapture', release);
  btn.addEventListener('pointermove', e => {
    if (e.pointerType !== 'mouse' || held.get(key) !== e.pointerId) return;
    const rect = btn.getBoundingClientRect();
    if (e.clientX < rect.left || e.clientX > rect.right ||
        e.clientY < rect.top || e.clientY > rect.bottom) release(e);
  });
});

function releaseKeys() {
  held.forEach((_, key) => sendKey(key, false));
  held.clear();
  document.querySelectorAll('[data-held]').forEach(button => delete button.dataset.held);
}
async function stopSession() {
  if (manualControlsLocked()) return;
  stopping = true;
  stopZoom();
  stopTaskZoom();
  document.getElementById('stop').disabled = true;
  document.getElementById('interrupt').disabled = true;
  releaseKeys();
  applyTaskLock();
  writeOutput('APP', 'Stop requested. Ending the control session.');
  if (await post('/api/cmd/stop')) {
    sessionStopped = true;
    cameraImage.removeAttribute('src');
    document.getElementById('camera-placeholder').textContent = 'Session ended';
    document.getElementById('frame-info').textContent = '—';
    document.getElementById('listen').disabled = true;
    document.getElementById('distortion-toggle').disabled = true;
    perceptionToggle.disabled = flowToggle.disabled = true;
    categoryButtons.forEach(button => { button.disabled = true; });
    recordingActive = false;
    recordingClock = null;
    document.getElementById('record-indicator').dataset.recording = 'false';
    recordButton.disabled = true;
    recordButton.setAttribute('aria-pressed', 'false');
    recordButton.textContent = 'RECORD';
    document.getElementById('recording-status').textContent = 'Session ended; recording is closing.';
    setStatusChip('motion-status', 'Stopped', 'ok');
    writeOutput('APP', 'Local session stopped. Verify Scrub Nurse separately.', 'warning');
  } else {
    stopping = false;
    document.getElementById('stop').disabled = false;
    document.getElementById('interrupt').disabled = interrupting;
  }
}
async function interruptMotion() {
  if (interrupting || stopping) return;
  interrupting = true;
  interruptGeneration++;
  freedriveWanted = false;
  stopZoom();
  stopTaskZoom();
  applyTaskLock();
  const button = document.getElementById('interrupt');
  button.disabled = true;
  releaseKeys();
  writeOutput('APP', 'Waiting for motion to stop.');
  if (await post('/api/cmd/interrupt') && !stopping) {
    writeOutput('APP', remoteBusy ? 'Interrupt requested; waiting for motion to stop.' :
      'Local motion interrupted. Check Scrub Nurse STOP acknowledgement.', 'warning');
  }
  interrupting = false;
  applyTaskLock();
}
async function calibrateFlex() {
  if (applyingLimits.has('flex')) return;
  const field = document.getElementById('flex-limit');
  const degrees = field.disabled ? undefined : limitFromInput(field);
  if (degrees === null) return;
  const planned = document.getElementById('calibrate').dataset.planned === 'true';
  const prompt = planned ?
    'Is the scope physically straight and the base at its intended zero? This saves the planned position without moving.' :
    'Release the jog controls. Is the scope straight and the base at its intended zero? The scope will stay still.';
  if (window.confirm(prompt)) {
    if (await post('/api/flex/calibrate', {degrees})) delete field.dataset.dirty;
  }
}
document.getElementById('interrupt').addEventListener('click', interruptMotion);
document.getElementById('stop').addEventListener('click', stopSession);
document.getElementById('arm-freedrive').addEventListener('click', toggleFreedrive);
document.getElementById('calibrate').addEventListener('click', calibrateFlex);
document.getElementById('arm-mode').addEventListener('click', () => post('/api/mode/arm'));
document.getElementById('arm-reset').addEventListener('click', () => post('/api/cmd/reset'));
document.getElementById('flex-return-zero').addEventListener('click', () => post('/api/flex/return_zero'));
document.getElementById('flex-recheck').addEventListener('click', () => post('/api/flex/recheck_startup'));

window.addEventListener('blur', () => { releaseKeys(); releaseFreedrive(); });
window.addEventListener('pagehide', () => { releaseKeys(); releaseFreedrive(); });
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { releaseKeys(); releaseFreedrive(); }
});
setInterval(() => {
  if (held.size) post('/api/key/heartbeat', {held: [...held.keys()]}, true);
  if (freedriveOwned && stateFeedReady && !document.hidden && !stopping && !interrupting) {
    fetch('/api/freedrive/heartbeat', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({lease: freedriveLease}), signal: AbortSignal.timeout(1000)
    }).then(response => { if (!response.ok) releaseFreedrive(); }).catch(releaseFreedrive);
  }
}, 250);

async function pollState() {
  try {
    const response = await fetch('/api/state', {signal: AbortSignal.timeout(3000)});
    if (!response.ok) throw new Error('State unavailable');
    const state = await response.json();
    if (sessionStopped) return;
    renderState(state);
    reportStatus('state-feed', 'APP', '');
  } catch (e) {
    if (sessionStopped) return;
    stateFeedReady = false;
    renderMeasurements();
    renderStatusBar({});
    renderTask(null);
    document.getElementById('procedure-status').textContent = '';
    document.getElementById('task-status').title = 'Task status unavailable; manual controls locked.';
    syncDeviceLimits('arm', null, null, null, false, false);
    syncDeviceLimits('flex', null, null, null, false, false);
    pullOutButton.disabled = true;
    ['pull-out', 'tracking', 'water-spray', 'gas-spray'].forEach(id => {
      document.getElementById(id).disabled = true;
      delete document.getElementById(id).dataset.activity;
    });
    releaseKeys();
    releaseFreedrive();
    applyTaskLock();
    document.querySelectorAll('button[data-key]').forEach(button => { button.disabled = true; });
    if (!stopping) reportStatus('state-feed', 'APP', `Control state unavailable. ${e.message}`, 'error');
  }
  if (!sessionStopped) setTimeout(pollState, 200);
}

const speedFieldIds = {arm: 'arm-linear-speed', flex: 'flex-speed'};
const applyingLimits = new Set();

function syncDeviceLimits(kind, current, maximum, speed, angleEditable, speedEditable, canApplyAngle = angleEditable) {
  const field = document.getElementById(`${kind}-limit`);
  const speedField = document.getElementById(speedFieldIds[kind]);
  const applying = applyingLimits.has(kind);
  if (Number.isFinite(maximum)) field.max = maximum;
  if (!field.dataset.dirty) field.value = current ?? '';
  if (!speedField.dataset.dirty) speedField.value = speed ?? '';
  field.disabled = !angleEditable || applying;
  field.dataset.apply = String(canApplyAngle);
  speedField.disabled = !speedEditable || applying;
  field.form.querySelector('button').disabled = applying || (!canApplyAngle && !speedEditable);
}

function limitFromInput(field) {
  if (!field.validity.valid || !Number.isInteger(field.valueAsNumber)) {
    writeOutput('CMD', `Enter a whole angle from ${field.min}° to ${field.max}°.`, 'error');
    return null;
  }
  return field.valueAsNumber;
}

for (const kind of ['arm', 'flex']) {
  const field = document.getElementById(`${kind}-limit`);
  const speedField = document.getElementById(speedFieldIds[kind]);
  const form = field.form;
  const button = form.querySelector('button');
  field.addEventListener('input', () => { field.dataset.dirty = 'true'; });
  speedField.addEventListener('change', () => { speedField.dataset.dirty = 'true'; });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (button.disabled || stopping || interrupting) return;
    const payload = {};
    if (field.dataset.dirty && !field.disabled && field.dataset.apply === 'true') {
      const degrees = limitFromInput(field);
      if (degrees === null) return;
      payload.degrees = degrees;
    }
    if (speedField.dataset.dirty && !speedField.disabled) {
      if (!speedField.validity.valid) {
        writeOutput('CMD', 'Choose a speed preset.', 'error');
        return;
      }
      payload.speed = Number(speedField.value);
    }
    if (!Object.keys(payload).length) {
      if (kind === 'flex' && field.dataset.dirty && !field.disabled && field.dataset.apply === 'false') {
        writeOutput('FLEX', 'Use CALIBRATE to save the first bend limit.');
      }
      return;
    }

    applyingLimits.add(kind);
    button.disabled = field.disabled = speedField.disabled = true;
    try {
      if (await post(`/api/limits/${kind}`, payload)) {
        if ('degrees' in payload) delete field.dataset.dirty;
        if ('speed' in payload) delete speedField.dataset.dirty;
        if (kind === 'arm' || field.dataset.modeled === 'true') {
          writeOutput(kind === 'arm' ? 'UR5' : 'FLEX', 'Limits applied.', 'success');
        }
      }
    } finally {
      applyingLimits.delete(kind);
    }
  });
}

const pullOutButton = document.getElementById('pull-out');
let pullOutPending = false;
pullOutButton.addEventListener('click', async () => {
  if (!pullOutButton.disabled && !pullOutPending && !stopping && !interrupting) {
    pullOutPending = true;
    pullOutButton.disabled = true;
    try { await post('/api/cmd/pull_out'); }
    finally { pullOutPending = false; }
  }
});

function formatReading(value, unit, decimals = 2) {
  return Number.isFinite(value) ? `${value.toFixed(decimals)}${unit}` : null;
}

function renderReadings(id, readings) {
  document.getElementById(id).innerHTML = readings.map(([label, value]) => value === null ?
    `<div class="unavailable"><dt>${label}</dt><dd aria-label="Unavailable">—</dd></div>` :
    `<div><dt>${label}</dt><dd>${value}</dd></div>`).join('');
}

function placeMarker(marker, x, y) {
  marker.style.left = `${50 + x * 40}%`;
  marker.style.top = `${50 - y * 40}%`;
}

function renderMotionPlot(id, point, limit, roll = null, outsideCone = null) {
  const plot = document.getElementById(id);
  const tip = plot.querySelector('.plot-tip');
  const rollAvailable = Number.isFinite(roll);
  const limited = limit > 0;
  const magnitude = point && Math.hypot(...point);
  const outside = outsideCone ?? (limited && magnitude > limit + 0.01);
  plot.dataset.outside = String(outside);
  plot.dataset.available = String(Boolean(point) || rollAvailable);
  tip.hidden = !point;
  if (point) {
    const scale = Math.max(limited ? limit : Math.max(10, Math.ceil(magnitude / 10) * 10), magnitude / 1.15);
    placeMarker(tip, point[0] / scale, point[1] / scale);
  }
  plot.title = outside ? 'Outside limit. Jog inward.' : '';
  const rollMarker = plot.querySelector('.roll');
  if (rollMarker) {
    rollMarker.hidden = !rollAvailable;
    if (rollAvailable) {
      const heading = roll * Math.PI / 180;
      placeMarker(rollMarker, -0.88 * Math.sin(heading), -0.88 * Math.cos(heading));
    }
  }
}

function renderMeasurements(s = {}) {
  document.querySelectorAll('.flex-joints span').forEach((span, index) => {
    const degrees = s.joints_deg?.[index];
    const angle = formatReading(degrees, '°', 1);
    span.textContent = angle === null ? '—' : (degrees >= 0 ? '+' : '') + angle;
  });
  const xyz = s.endoscope_link_pose_base?.position_m;
  document.getElementById('link-position').textContent = xyz?.length === 3 && xyz.every(Number.isFinite)
    ? xyz.map(v => v.toFixed(3)).join(' · ') + ' m' : '—';
  const armMode = document.getElementById('arm-mode');
  armMode.textContent = !s.arm_mode ? 'Toggle mode' : s.arm_mode === 'rcm' ? 'RCM MODE' : 'LINEAR MODE';
  armMode.setAttribute('aria-pressed', String(s.arm_mode === 'rcm'));

  const rcm = s.arm_mode === 'rcm' ? s.rcm_tip_angles : null;
  renderMotionPlot('rcm-plot', rcm, s.rcm_cone_deg, null, s.rcm_outside_cone);
  document.getElementById('rcm-tilt').textContent = rcm ? formatReading(Math.hypot(...rcm), '°', 1) : '—';
  document.getElementById('arm-limit-value').textContent = formatReading(s.rcm_cone_deg, '°', 0) ?? '—';
  const insertion = s.arm_mode === 'rcm' && Number.isFinite(s.rcm_insertion_m) ?
    Math.round(s.rcm_insertion_m * 10000) / 10 : null;
  const insertionText = formatReading(insertion, ' mm', 1) ?? '—';
  document.getElementById('rcm-insertion').textContent = `${insertion > 0 ? '+' : ''}${insertionText}`;

  const flex = s.flex_hardware;
  const roll = flex ? flex.roll : s.flex_base_yaw;
  const bend = flex ? flex.bend : s.flex_theta_total_deg;
  const limit = flex ? flex.bend_limit : s.flex_model_bend_limit;
  const point = flex ? flex.bend_point : s.flex_model_bend_point;
  const planned = point && flex && (!flex.calibrated || flex.planned_feedback);
  const bendLabel = planned ? 'Planned bend' : point && !flex ? 'Modeled bend' : 'Bend';
  renderMotionPlot('flex-plot', point ? [-point[0], point[1]] : null, limit, roll);

  const flexState = document.getElementById('flex-state');
  flexState.title = planned ? `Planned positions relative to ${flex.planned_zero ? 'the saved zero' : 'startup'}` :
    point && !flex ? 'Modeled FlexEndo positions' : '';
  renderReadings('flex-state', [
    [bendLabel, formatReading(bend, '°', 1)],
    ['Roll', formatReading(roll, '°', 1)],
    ['Bend limit', limit === 0 ? 'Uncapped' : formatReading(limit, '°', 0)]
  ]);
  document.getElementById('tendon-label').textContent = flex ? 'Tendon ΔL (mm)' : 'Tendon length (mm)';
  renderReadings('tendons', ['R', 'G', 'B', 'Y'].map((name, index) => {
    const length = flex ? flex.tendons?.[index] : s.tendons?.[name]?.[0];
    return [flex || !s.tendons ? `T${index + 1}` : name, formatReading(length, '')];
  }));
}

function setStatusChip(id, label, tone = '') {
  const chip = document.getElementById(id);
  chip.dataset.tone = tone;
  chip.querySelector('dd').textContent = label;
}

function renderStatusBar(s) {
  renderScrub(s.scrub_nurse);
  const chips = systemStatus(s, {sessionStopped, stopping, interrupting, currentTask});
  for (const [id, chip] of Object.entries(chips)) setStatusChip(id, chip.label, chip.tone);
}

function renderState(s) {
  stateFeedReady = true;
  freedriveActive = s.freedrive_active === true;
  freedriveBusy = freedriveActive || s.freedrive_transition === true;
  if (!freedriveBusy && !freedrivePending) freedriveOwned = freedriveWanted = false;
  remoteBusy = Boolean(s.stopping || s.interrupting);
  renderTask(s.task);
  renderMeasurements(s);
  renderStatusBar(s);
  const flex = s.flex_hardware;
  const hardware = Boolean(flex);
  document.getElementById('flex-model-controls').hidden = hardware;
  document.getElementById('flex-hardware-controls').hidden = !hardware;
  robotAvailable = hardware || s.arm_enabled === true;
  document.getElementById('flex-return-zero').hidden = !hardware;
  if (!hardware) document.getElementById('flex-recheck').hidden = true;
  document.getElementById('flex-calibration').hidden = !hardware;
  const tracking = document.getElementById('tracking');
  const flexReady = hardware && flex.connected && flex.positioning_ready && !flex.fault;
  const armReady = s.relay_connected && s.joints_received && s.kinematics_ready && !s.motion_fault;
  const rcmReady = armReady && s.arm_mode === 'rcm' && s.rcm_enabled;
  const sprayBusy = Boolean(flex?.spray_busy);
  const controlsAvailable = !manualControlsLocked() && !s.stopping && !s.interrupting && !freedriveBusy && !freedrivePending;
  const freedriveButton = document.getElementById('arm-freedrive');
  freedriveButton.setAttribute('aria-pressed', String(freedriveActive));
  freedriveButton.textContent = freedriveActive ? 'EXIT FREEDRIVE' : 'FREEDRIVE';
  freedriveButton.title = freedriveActive ? 'Exit Freedrive and hold the current pose' : 'Enter hand guiding';
  freedriveButton.disabled = manualControlsLocked() || freedrivePending || s.freedrive_transition === true ||
    (!freedriveActive && (!s.arm_enabled || !armReady || s.arm_moving !== false || sprayBusy ||
      s.pull_out_active || s.tracking || (hardware && (!flex.connected || flex.fault ||
        flex.moving !== false || flex.busy || flex.tracking))));
  reportStatus('freedrive', 'ARM', freedriveActive ? 'Freedrive active · hand guiding. Click FREEDRIVE again or INTERRUPT to exit.' : '');
  const limitEditable = controlsAvailable && !sprayBusy;
  document.querySelectorAll('button[data-key^="arm_"]').forEach(button => {
    button.disabled = !armReady || !limitEditable;
  });
  document.querySelectorAll('#flex-model-controls button').forEach(button => {
    button.disabled = !s.arm_enabled || !armReady || !limitEditable;
  });
  const armLimitReady = armReady && s.arm_moving === false && limitEditable;
  const armSpeedEditable = armLimitReady && !s.pull_out_active && !s.tracking && !flex?.tracking;
  syncDeviceLimits('arm', s.rcm_cone_deg, s.rcm_cone_max_deg, s.arm_linear_speed_mm_s, armSpeedEditable, armSpeedEditable);
  document.getElementById('arm-reset').disabled = !armReady || !limitEditable;
  document.getElementById('arm-mode').disabled = (!armReady && s.arm_mode !== 'rcm') || !limitEditable;
  document.getElementById('flex-limit').dataset.modeled = String(!hardware);
  reportStatus('arm-fault', 'ARM', s.motion_fault, s.stopping ? 'info' : 'error');
  reportStatus('arm-kinematics', 'ARM', s.arm_enabled && s.kinematics_ready === false ? 'Kinematics unavailable.' : '', 'error');
  reportStatus('arm-mode', 'ARM', armReady ? `Arm mode ${s.arm_mode.toUpperCase()}.` : '');
  tracking.setAttribute('aria-pressed', String(currentTask?.id === 16));
  tracking.disabled = taskPending || remoteBusy || interrupting || stopping || sessionStopped || !stateFeedReady ||
    !scopeVisionEnabled || Boolean(currentTask?.error) || (currentTask?.id !== 16 &&
      (!flexReady || !flex.tracking_horizon_supported || !rcmReady || selectedCategory === null));
  reportStatus('tracking', 'TRACKING', flex?.tracking_state);
  const readyToWithdraw = s.pull_out_state === 'ready';
  pullOutButton.disabled = pullOutPending || !limitEditable || !rcmReady || s.arm_moving !== false ||
    (s.pull_out_active && !readyToWithdraw) ||
    (hardware && (!flexReady || (flex.busy && !readyToWithdraw) || flex.tracking));
  setActivity(pullOutButton, {preparing: 'moving', retracting: 'moving'}[s.pull_out_state] || s.pull_out_state);
  setActivity(tracking, flex?.tracking_indicator);
  const instruction = {preparing: 'Pull Out: moving to zero.',
    ready: 'At zero. Verify straightness and a clear path; press PULL OUT again to withdraw.',
    retracting: 'Pull Out: withdrawing.', complete: 'Pull Out complete.'}[s.pull_out_state] || '';
  document.getElementById('procedure-status').textContent = s.rcm_outside_cone
    ? 'Outside RCM limit. Jog inward.' : flex?.spray_action === 'clean lens' ? flex.spray_message : instruction;


  if (flex) {
    const ready = flex.connected && !flex.fault;
    const flexSpeedEditable = limitEditable && ready && !flex.busy && !flex.tracking;
    const calibrate = document.getElementById('calibrate');
    calibrate.disabled = !controlsAvailable || !ready || flex.busy || flex.tracking || flex.setup_encoder_mismatch;
    calibrate.dataset.planned = String(flex.planned_feedback);
    const editable = limitEditable && !calibrate.disabled && flex.bend_limit_supported;
    syncDeviceLimits('flex', flex.bend_limit || flex.bend_limit_default, flex.bend_limit_max,
      flex.speed_limit_deg_s, editable, flexSpeedEditable, editable && flex.bend_limit > 0);
    const recheck = document.getElementById('flex-recheck');
    recheck.hidden = !flex.startup_recheck && !flex.recheck_pending;
    recheck.disabled = !controlsAvailable || flex.recheck_pending;
    document.getElementById('flex-return-zero').disabled =
      !controlsAvailable || !ready || flex.busy || flex.tracking || !(flex.calibrated || flex.planned_zero);
    document.querySelectorAll('#flex-hardware-controls button').forEach(button => {
      const needsRollSupport = button.dataset.key.startsWith('flex_roll_') && !flex.roll_jog_supported;
      button.disabled = !limitEditable || !ready || flex.setup_encoder_mismatch || needsRollSupport;
    });
    reportStatus('flex-fault', 'FLEX', flex.fault ? `GTS fault ${flex.fault}${flex.fault_detail ? ' · ' + flex.fault_detail : ''}` : '', 'error');
    reportStatus('flex-recovery', 'FLEX', flex.startup_recheck ?
      'Check Flex drive power, the shared I/O connection, and the alarm and limit inputs. Then recheck Flex inputs.' :
      flex.fault ? 'Resolve the GTS fault and restart the session.' : '', 'warning');
    reportStatus('flex-encoder', 'FLEX', flex.setup_encoder_mismatch ?
      'Setup blocked. Planned travel and encoder feedback disagree. See the driver console.' : '', 'error');
    reportStatus('flex-setup', 'FLEX', ready && !flex.calibrated && !flex.planned_zero && !flex.setup_encoder_mismatch ?
      'Straighten and align Flex before calibrating. CALIBRATE also saves the bend limit.' : '', 'warning');
    reportStatus('flex-capability', 'FLEX', ready && (!flex.bend_limit_supported || !flex.roll_jog_supported) ?
      'Rebuild and restart the Flex driver for adjustable bend limits and coordinated roll jogging.' : '', 'warning');
    reportStatus('tracking-capability', 'TRACKING', ready && !flex.tracking_horizon_supported ?
      'Rebuild and restart the Flex driver for horizon-constrained tracking and the expanded bend range.' : '', 'warning');
    reportStatus('flex-message', 'FLEX', flex.message);
  } else {
    const editable = Boolean(s.arm_enabled && limitEditable && !s.pull_out_active && !s.tracking);
    syncDeviceLimits('flex', s.flex_model_bend_limit, s.flex_model_bend_max_deg, s.flex_model_speed_deg_s,
      editable, editable);
  }
  const sprayReady = controlsAvailable && flex?.connected && !flex.fault && !flex.spray_error &&
    !flex.busy && flex.moving === false && !flex.tracking && (s.arm_enabled === false || (armReady && s.arm_moving === false));
  [['water-spray', 'water spray', 'water_ready'], ['gas-spray', 'gas spray', 'gas_ready']].forEach(([id, action, capability]) => {
    const button = document.getElementById(id);
    const active = flex?.spray_action === action;
    button.disabled = !controlsAvailable || (!active && !(sprayReady && flex[capability]));
    button.title = flex?.connected && !flex[capability] ?
      (id === 'water-spray' ? 'Water pump unavailable (GTS axis 6). Check pump power and the driver console.' :
        'Gas pump unavailable. Check the serial connection and the driver console.') :
      (id === 'water-spray' ? 'Hold to spray water; release to stop' : 'Hold to spray gas; release to stop');
    button.setAttribute('aria-pressed', String(active));
    setActivity(button, active ? 'active' : '');
  });
  reportStatus('spray-message', 'SPRAY', flex?.spray_message || '');
  reportStatus('spray-error', 'SPRAY', flex?.spray_error || '', 'error');
  reportStatus('water-unavailable', 'SPRAY', flex?.connected && !flex.fault && !flex.spray_error &&
    !flex.water_ready && flex.gas_ready ?
    'Water pump unavailable (GTS axis 6). Check pump power and the driver console.' : '', 'warning');
  applyTaskLock();
  const taskZoom = [3, 4].includes(currentTask?.id) || taskPending || stopping || sessionStopped;
  zoomSlider.disabled = taskZoom;
  zoomPresets.forEach(button => { button.disabled = taskZoom; });
  zoomIn.disabled = taskZoom || cameraZoom === 2;
  zoomOut.disabled = taskZoom || cameraZoom === 1;
  if (taskZoom) stopZoom();
  categoryButtons.forEach(button => { button.disabled = !scopeVisionEnabled || currentTask?.id === 16; });
  document.getElementById('perception-toggle').disabled = !scopeVisionEnabled || currentTask?.id === 16 || taskPending || s.stopping || s.interrupting || document.getElementById('perception-toggle').dataset.pending === 'true';
  const flowToggle = document.getElementById('flow-toggle');
  flowToggle.disabled = !scopeVisionEnabled || currentTask?.id === 16 || taskPending || s.stopping || s.interrupting ||
    flowToggle.dataset.pending === 'true';
}

function setActivity(button, state) {
  if (!state || state === 'idle' || state === 'unavailable') delete button.dataset.activity;
  else button.dataset.activity = state;
}

const cameraImage = document.getElementById('camera-feed');
const zoomSlider = document.getElementById('camera-zoom');
const zoomRatio = document.getElementById('camera-zoom-ratio');
const zoomIn = document.getElementById('zoom-in');
const zoomOut = document.getElementById('zoom-out');
const zoomPresets = document.querySelectorAll('[data-zoom]');
let cameraZoom = 1;
let zoomFrame = null;
let zoomOwner = null;
const ZOOM_RATE_PER_MS = 0.0002;
let taskZoomFrame = null;
let taskZoomTarget = null;
let taskZoomKey = null;
let zoomToPublish = null, zoomPublishTimer = null, zoomPublishing = false;

function queueCameraZoom(zoom) {
  if (!currentTask || [3, 4].includes(currentTask.id) || taskPending || interrupting || stopping || sessionStopped) return;
  zoomToPublish = {zoom, revision: currentTask.revision};
  if (zoomPublishTimer === null && !zoomPublishing) zoomPublishTimer = setTimeout(publishCameraZoom, 80);
}

async function publishCameraZoom() {
  zoomPublishTimer = null;
  const update = zoomToPublish;
  zoomToPublish = null;
  if (!update || update.revision !== currentTask?.revision || [3, 4].includes(currentTask?.id)
      || taskPending || interrupting || stopping || sessionStopped) return;
  zoomPublishing = true;
  let retry = false;
  try {
    const response = await fetch('/api/camera/zoom', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(update), signal: AbortSignal.timeout(3000)
    });
    if (!response.ok && response.status !== 409) throw new Error('Could not synchronize camera zoom');
    reportStatus('camera-zoom', 'CAMERA', '');
  } catch (error) {
    // Keep the latest value for recovery; never replay an old task revision.
    if (!zoomToPublish) zoomToPublish = update;
    retry = true;
    reportStatus('camera-zoom', 'CAMERA', error.message, 'error');
  } finally {
    zoomPublishing = false;
    if (zoomToPublish) zoomPublishTimer = setTimeout(publishCameraZoom, retry ? 500 : 80);
  }
}

function stopZoom() {
  cancelAnimationFrame(zoomFrame);
  zoomFrame = null;
  zoomOwner = null;
}

function stopTaskZoom() {
  cancelAnimationFrame(taskZoomFrame);
  taskZoomFrame = null;
  taskZoomTarget = null;
  taskZoomKey = null;
}

function syncTaskZoom(task, animate = true) {
  const active = [3, 4].includes(task.id);
  if (!Number.isFinite(task.zoom)) { stopTaskZoom(); return; }
  if (!active || task.error) {
    stopTaskZoom();
    setCameraZoom(task.zoom, active, false);
    return;
  }
  if (document.hidden) { stopTaskZoom(); return; }
  const key = `${task.id}:${task.revision}`;
  if (taskZoomKey !== key) {
    stopTaskZoom();
    stopZoom();
    taskZoomKey = key;
    if (animate) setCameraZoom(task.zoom, true);
    taskZoomTarget = Math.min(2, Math.max(1, task.zoom));
  } else {
    // A delayed HTTP response from this invocation must not reverse the view.
    const confirmed = task.id === 3 ? Math.max(taskZoomTarget, task.zoom) : Math.min(taskZoomTarget, task.zoom);
    taskZoomTarget = Math.min(2, Math.max(1, confirmed));
  }
  if (!animate || task.phase === 'starting') {
    cancelAnimationFrame(taskZoomFrame);
    taskZoomFrame = null;
    return;
  }
  if (taskZoomFrame !== null || taskZoomTarget === cameraZoom) return;
  let previousTime = performance.now();
  const advance = time => {
    taskZoomFrame = null;
    if (taskZoomTarget === null || document.hidden) { stopTaskZoom(); return; }
    const elapsed = Math.min(100, Math.max(0, time - previousTime));
    previousTime = time;
    const delta = taskZoomTarget - cameraZoom;
    const step = Math.min(Math.abs(delta), elapsed * ZOOM_RATE_PER_MS);
    // Animate only toward confirmed server feedback: no extrapolation during
    // network stalls, and new polls do not restart an in-progress animation.
    setCameraZoom(step === Math.abs(delta) ? taskZoomTarget : cameraZoom + Math.sign(delta) * step, true);
    if (cameraZoom !== taskZoomTarget) taskZoomFrame = requestAnimationFrame(advance);
  };
  taskZoomFrame = requestAnimationFrame(advance);
}

function setCameraZoom(value, taskControlled = false, publish = true) {
  if (!Number.isFinite(value)) return;
  cameraZoom = Math.min(2, Math.max(1, value));
  const label = `${Number(cameraZoom.toFixed(2))}×`;
  // Enlarge around the center; the camera viewport clips the outer image.
  cameraImage.style.transform = `scale(${cameraZoom})`;
  if (publish && !taskControlled) queueCameraZoom(cameraZoom);
  zoomSlider.value = cameraZoom;
  zoomSlider.setAttribute('aria-valuetext', label);
  zoomRatio.value = label;
  zoomIn.disabled = taskControlled || cameraZoom === 2;
  zoomOut.disabled = taskControlled || cameraZoom === 1;
  zoomPresets.forEach(button => {
    button.setAttribute('aria-pressed', String(Number(button.dataset.zoom) === cameraZoom));
  });
  if (cameraZoom === 1 || cameraZoom === 2) stopZoom();
}

zoomSlider.addEventListener('input', () => {
  stopZoom();
  setCameraZoom(Number(zoomSlider.value));
});
zoomPresets.forEach(button => button.addEventListener('click', () => {
  stopZoom();
  setCameraZoom(Number(button.dataset.zoom));
}));

function startZoom(direction, owner) {
  if ((direction > 0 ? zoomIn : zoomOut).disabled) return;
  stopZoom();
  zoomOwner = owner;
  setCameraZoom(cameraZoom + direction * 0.005);
  let previousTime = performance.now();
  const advance = time => {
    // 0.2x per second, with small frame updates and no jump after a stall.
    const elapsed = Math.min(100, Math.max(0, time - previousTime));
    previousTime = time;
    setCameraZoom(cameraZoom + direction * elapsed * ZOOM_RATE_PER_MS);
    if (zoomOwner !== null) zoomFrame = requestAnimationFrame(advance);
  };
  if (zoomOwner !== null) zoomFrame = requestAnimationFrame(advance);
}

[[zoomIn, 1], [zoomOut, -1]].forEach(([button, direction]) => {
  button.addEventListener('pointerdown', event => {
    if (event.button !== 0 || button.disabled) return;
    event.preventDefault();
    button.setPointerCapture(event.pointerId);
    startZoom(direction, event.pointerId);
  });
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(type => {
    button.addEventListener(type, event => {
      if (zoomOwner === event.pointerId) stopZoom();
    });
  });
  button.addEventListener('blur', stopZoom);
  // Assistive technology and programmatic clicks have no pointer press.
  button.addEventListener('click', event => {
    if (event.detail === 0 && !button.disabled) {
      stopZoom();
      setCameraZoom(cameraZoom + direction * 0.01);
    }
  });
});
window.addEventListener('blur', () => { stopZoom(); stopTaskZoom(); });
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { stopZoom(); stopTaskZoom(); }
});
setCameraZoom(1, false, false);

const categoryButtons = new Map();
document.getElementById('tracking').addEventListener('click', event => {
  if (event.currentTarget.disabled) return;
  if (currentTask?.id === 16) interruptMotion();
  else selectTask(16);
});
let selectedCategory = null;
let viewRevision = -1;
let categoryRequest = Promise.resolve();
let categoryPending = 0;
let categorySignature = '';
let perceptionMode = 'test';
const perceptionToggle = document.getElementById('perception-toggle');
const flowToggle = document.getElementById('flow-toggle');
perceptionToggle.addEventListener('click', () => {
  if (perceptionToggle.disabled) return;
  categoryPending++;
  perceptionToggle.dataset.pending = 'true';
  flowToggle.dataset.pending = 'true';
  perceptionToggle.disabled = true;
  categoryRequest = categoryRequest.then(async () => {
    try {
      const response = await fetch('/api/camera/mode', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({mode: perceptionMode === 'test' ? 'full' : 'test', revision: viewRevision}),
        signal: AbortSignal.timeout(3000)
      });
      const camera = await response.json();
      if (!response.ok) throw new Error(camera.error || 'Could not switch perception mode');
      renderCamera(camera);
    } catch (error) {
      writeOutput('SCOPE', error.message, 'error');
    } finally {
      categoryPending--;
      delete perceptionToggle.dataset.pending;
      if (categoryPending === 0) delete flowToggle.dataset.pending;
      perceptionToggle.disabled = !scopeVisionEnabled || currentTask?.id === 16 || taskPending || categoryPending > 0 || stopping;
      flowToggle.disabled = !scopeVisionEnabled || currentTask?.id === 16 || taskPending || categoryPending > 0 || stopping ||
        flowToggle.dataset.pending === 'true';
    }
  });
});

flowToggle.addEventListener('click', () => {
  if (flowToggle.disabled) return;
  const enabled = flowToggle.getAttribute('aria-pressed') !== 'true';
  categoryPending++;
  flowToggle.dataset.pending = 'true';
  flowToggle.disabled = true;
  categoryRequest = categoryRequest.then(async () => {
    try {
      const response = await fetch('/api/camera/flow', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({enabled, revision: viewRevision}),
        signal: AbortSignal.timeout(3000)
      });
      const camera = await response.json();
      if (!response.ok) throw new Error(camera.error || 'Could not change flow refinement');
      renderCamera(camera);
    } catch (error) {
      writeOutput('YOLO', error.message, 'error');
    } finally {
      categoryPending--;
      if (categoryPending === 0) delete flowToggle.dataset.pending;
      flowToggle.disabled = !scopeVisionEnabled || currentTask?.id === 16 || taskPending || categoryPending > 0 || stopping;
      perceptionToggle.disabled = !scopeVisionEnabled || currentTask?.id === 16 || taskPending || categoryPending > 0 || stopping;
    }
  });
});

function renderPerception(camera) {
  renderCameraCorrection(camera, currentTask?.id === 16 || taskPending || categoryPending > 0 ||
    interrupting || stopping || sessionStopped);
  perceptionMode = camera.mode || 'test';
  const scopeEnabled = scopeVisionEnabled = camera.scope_enabled !== false;
  const vision = !scopeEnabled ? 'Disabled' : camera.error || camera.detection_error ? 'Error' :
    ({ready:'Ready', loading:'Loading', error:'Error'})[camera.vision_status] || 'Unavailable';
  setStatusChip('scope-status', vision, vision === 'Error' ? 'error' : vision === 'Ready' ? 'ok' : '');
  const full = perceptionMode === 'full';
  const flowEnabled = scopeEnabled && camera.flow_enabled !== false;
  document.getElementById('category-options').dataset.mode = perceptionMode;
  perceptionToggle.textContent = !scopeEnabled ? 'SCOPE OFF' : full ? 'FULL MODE' : 'TEST MODE';
  perceptionToggle.setAttribute('aria-pressed', String(scopeEnabled && full));
  perceptionToggle.disabled = !scopeEnabled || currentTask?.id === 16 || taskPending || categoryPending > 0 || stopping;
  perceptionToggle.title = scopeEnabled
    ? full ? 'Switch to test bounding-box detection' : 'Switch to full surgical segmentation and stage recognition'
    : 'SCOPE is disabled for this session';
  flowToggle.setAttribute('aria-pressed', String(flowEnabled));
  flowToggle.disabled = !scopeEnabled || currentTask?.id === 16 || taskPending || categoryPending > 0 || stopping ||
    flowToggle.dataset.pending === 'true';
  flowToggle.title = scopeEnabled
    ? flowEnabled ? 'Disable optical-flow refinement' : 'Enable optical-flow refinement'
    : 'SCOPE is disabled for this session';
  document.getElementById('perception-mode-label').textContent =
    !scopeEnabled ? 'SCOPE disabled · Preview only' :
      `${full ? 'Full · masks' : 'Test · boxes'}${camera.vision_status === 'loading' ? ' · Loading…' : camera.vision_status === 'error' ? ' · Unavailable' : ''}`;
  renderSurgicalStage(camera);
  const stage = camera.stage?.top3?.[0];
  const details = document.getElementById('stage-details');
  details.hidden = !full || !scopeEnabled || !stage;
  if (!details.hidden) {
    const phase = camera.stage.phases?.find(item => item.id === stage.id);
    document.getElementById('stage-summary').textContent =
      `Stage ${stage.id} · ${phase?.name || ''} · ${Math.round(stage.prob * 100)}%`;
  }
  document.getElementById('frame-info').textContent = camera.ready && camera.capture_size
    ? camera.capture_size.join(' × ') + (Number.isFinite(camera.stream_fps) ? ` · ${camera.stream_fps} fps` : '') : '—';
  document.getElementById('camera-placeholder').textContent = camera.error || 'Waiting for camera…';
  document.getElementById('category-count').textContent = scopeEnabled ? `YOLO · ${categoryButtons.size} classes` : 'Preview only';
  document.getElementById('detection').textContent = scopeEnabled
    ? categoryButtons.get(selectedCategory)?.dataset.label || 'All classes' : '';
}

function renderCamera(camera) {
  if (sessionStopped || camera.revision < viewRevision) return;
  viewRevision = camera.revision;
  if (camera.categories && JSON.stringify(camera.categories) !== categorySignature) renderCategoryButtons(camera.categories);
  selectedCategory = camera.category;
  renderPerception(camera);
  reportStatus('detector-state', 'YOLO', camera.detection_error || '', 'error');
  categoryButtons.forEach((button, id) => {
    button.setAttribute('aria-pressed', String(id === selectedCategory));
  });
  reportStatus('category', 'YOLO', camera.scope_enabled === false ? 'SCOPE is disabled; camera preview only.' :
    selectedCategory === null ? 'Showing all categories.' :
    `Showing ${categoryButtons.get(selectedCategory)?.dataset.label.toLowerCase() || 'selected category'}.`);

  const url = `/api/camera/stream?revision=${viewRevision}`;
  if (camera.ready) {
    reportStatus('camera-state', 'CAMERA', '');
    if (cameraImage.getAttribute('src') !== url) cameraImage.src = url;
  } else {
    cameraImage.removeAttribute('src');
    reportStatus('camera-state', 'CAMERA', camera.error || 'Waiting for a camera frame…', camera.error ? 'error' : 'info');
  }
}

cameraImage.addEventListener('error', () => {
  cameraImage.removeAttribute('src');
  if (!stopping) reportStatus('camera-stream', 'CAMERA', 'Camera stream interrupted.', 'error');
});
cameraImage.addEventListener('load', () => {
  reportStatus('camera-stream', 'CAMERA', '');
});

function changeCategory(id) {
  categoryPending++;
  flowToggle.dataset.pending = 'true';
  flowToggle.disabled = true;
  perceptionToggle.disabled = true;
  categoryRequest = categoryRequest.then(async () => {
    try {
      const response = await fetch('/api/camera/category', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({category: selectedCategory === id ? null : id, revision: viewRevision}),
        signal: AbortSignal.timeout(3000)
      });
      const camera = await response.json();
      if (!response.ok) throw new Error(camera.error || 'Could not change the category');
      renderCamera(camera);
    } catch (error) {
      writeOutput('YOLO', error.message, 'error');
    } finally {
      categoryPending--;
      if (categoryPending === 0) delete flowToggle.dataset.pending;
      perceptionToggle.disabled = currentTask?.id === 16 || taskPending || categoryPending > 0 || stopping ||
        perceptionToggle.dataset.pending === 'true';
      flowToggle.disabled = currentTask?.id === 16 || taskPending || categoryPending > 0 || stopping ||
        flowToggle.dataset.pending === 'true';
    }
  });
}

async function pollCamera() {
  try {
    const response = await fetch('/api/camera/state', {signal: AbortSignal.timeout(3000)});
    if (!response.ok) throw new Error('Camera status unavailable');
    const camera = await response.json();
    if (!categoryPending) renderCamera(camera);
  } catch (error) {
    if (sessionStopped) return;
    scopeVisionEnabled = false;
    cameraImage.removeAttribute('src');
    document.getElementById('camera-placeholder').textContent = 'Camera unavailable';
    document.getElementById('frame-info').textContent = '—';
    document.getElementById('stage-details').hidden = true;
    document.getElementById('stage-status').hidden = false;
    document.getElementById('stage-status').textContent = 'Stage unavailable';
    document.getElementById('distortion-toggle').disabled = true;
    perceptionToggle.disabled = flowToggle.disabled = true;
    applyTaskLock();
    setStatusChip('scope-status', 'Unavailable', 'warning');
    if (!stopping) reportStatus('camera-state', 'CAMERA', error.message, 'error');
  }
  if (!sessionStopped) setTimeout(pollCamera, 400);
}

function renderCategoryButtons(categories) {
  categorySignature = JSON.stringify(categories);
  const options = document.getElementById('category-options');
  options.replaceChildren();
  categoryButtons.clear();
  for (const {id, label, color} of categories) {
    const button = document.createElement('button');
    button.type = 'button';
    button.disabled = !scopeVisionEnabled || currentTask?.id === 16;
    button.dataset.label = label;
    button.style.setProperty('--class-color', color);
    button.setAttribute('aria-pressed', 'false');
    button.dataset.id = id;
    button.title = `${id} · ${label}`;
    button.textContent = label;
    button.addEventListener('click', () => changeCategory(id));
    categoryButtons.set(id, button);
    options.appendChild(button);
  }
}

let diagnosticCursor = 0;
let diagnosticFailure = false;
async function pollDiagnostics() {
  try {
    const response = await fetch(`/api/diagnostics?after=${diagnosticCursor}`, {signal: AbortSignal.timeout(3000)});
    if (!response.ok) throw new Error('Server diagnostics unavailable.');
    const result = await response.json();
    for (const row of result.messages || []) writeOutput(row.source, row.message, row.level, false);
    diagnosticCursor = result.sequence;
    diagnosticFailure = false;
  } catch (error) {
    if (!diagnosticFailure) writeOutput('APP', error.message, 'warning', false);
    diagnosticFailure = true;
  }
  if (!sessionStopped) setTimeout(pollDiagnostics, 500);
}

async function init() {
  pollDiagnostics();
  pollRecording();
  const cfg = await (await fetch('/api/config')).json();
  for (const name of cfg.scrub_tools || []) {
    scrubTool.add(new Option(name.replaceAll('_', ' '), name));
  }
  renderTaskButtons(cfg.tasks);
  renderCategoryButtons(cfg.categories);
  pollState();
  pollStreams();
  pollCamera();
}
renderMeasurements();
applyTaskLock();
init().catch(error => {
  writeOutput('APP', `Could not load the control panel. ${error.message}`, 'error');
});
