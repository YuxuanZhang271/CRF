// Shared speech panel hooks.
const stopping = false, sessionStopped = false;
const element = id => document.getElementById(id);
function setStatusChip(id, label, tone) {
  element(id).textContent = label;
  element(id).dataset.tone = tone;
}
function writeOutput(source, message) {
  element('error').textContent = source + ' · ' + message;
}

element('interrupt').onclick = async () => {
  try {
    const response = await fetch('/api/cmd/interrupt', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: '{}', signal: AbortSignal.timeout(4000)});
    if (!response.ok) throw new Error((await response.json()).error);
    element('error').textContent = '';
  } catch (error) { writeOutput('STOP unconfirmed', error.message); }
};

const recordButton = element('record');
let active = false, saving = false, lastEvents = '';
recordButton.onclick = async () => {
  if (saving || (active && !confirm('Stop and save the recording?'))) return;
  saving = recordButton.disabled = true;
  try {
    const response = await fetch('/api/recording/' + (active ? 'stop' : 'start'), {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({confirmed: active})
    });
    const result = await response.json();
    if (!response.ok || result.error) throw new Error(result.error);
    element('error').textContent = '';
  } catch (error) { writeOutput('Recording', error.message); }
  finally { saving = false; }
};

function showEvents(events) {
  const key = JSON.stringify(events);
  if (key === lastEvents) return;
  lastEvents = key;
  element('messages').replaceChildren(...events.map(({packet, topic}) => {
    const line = document.createElement('div');
    const {body, data, type, timestamp} = packet;
    const time = timestamp ? new Date(timestamp).toLocaleTimeString() : '';
    const task = Number.isInteger(data?.taskId) ? 'Task ' + data.taskId : '';
    line.textContent = [time, type, task, body.action, body.target, body.state, body.code, body.message,
      data?.requestId].filter(Boolean).join(' · ');
    line.title = topic + '\n' + JSON.stringify(packet, null, 2);
    return line;
  }));
}

const verifyButton = element('confirm-idle');
verifyButton.onclick = async () => {
  const requestId = verifyButton.dataset.request;
  if (!confirm('Have you verified at the remote controller that the robot is idle and no action is queued? This only clears the local hold.')) return;
  try {
    const reply = await fetch('/api/voice/confirm-idle', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({requestId, verified: true})});
    if (!reply.ok) throw new Error((await reply.json()).error);
    element('error').textContent = '';
    verifyButton.hidden = true;
  } catch (error) { writeOutput('MQTT', error.message); }
};

async function refresh() {
  try {
    const response = await fetch('/api/voice', {signal: AbortSignal.timeout(3000)});
    const {mqtt, recording} = await response.json();
    setStatusChip('connection', mqtt.broker + (mqtt.connected ? ' · Connected' : ' · Offline'),
      mqtt.connected ? 'ok' : 'error');
    element('peer').textContent = mqtt.peer_online ? 'Scrub-nurse heartbeat received'
      : 'Waiting for scrub-nurse heartbeat · Only Stop can be sent';
    verifyButton.hidden = !mqtt.unresolved;
    verifyButton.dataset.request = mqtt.unresolved?.data.requestId || '';
    element('pending').textContent = mqtt.unresolved
      ? 'Outcome unknown · ' + mqtt.unresolved.body.action + ' · ' + mqtt.unresolved.data.requestId +
        ' · Turn LISTEN off and verify remote idle before clearing. Only Stop allowed.'
      : mqtt.pending
      ? 'Awaiting final response · ' + mqtt.pending.body.action + ' · Only Stop allowed'
      : 'No pending command';
    if (mqtt.stop) {
      const status = mqtt.stop_unconfirmed ? 'STOP UNCONFIRMED' : 'Awaiting stop confirmation';
      element('pending').textContent = status + ' · ' + mqtt.stop.data.requestId +
        ' · Motion blocked. Check the remote controller.' +
        (mqtt.pending || mqtt.unresolved ? ' · ' + element('pending').textContent : '');
    }
    showEvents(mqtt.events);
    if (!saving) {
      active = recording.active;
      recordButton.disabled = false;
      recordButton.setAttribute('aria-pressed', String(active));
      recordButton.textContent = active ? 'STOP RECORDING' : 'RECORD';
      element('session').textContent = recording.error || [
        active ? 'Recording · ' + Math.floor(recording.elapsed_s) + ' s' : 'Recording off',
        recording.session].filter(Boolean).join(' · ');
    }
  } catch (error) {
    recordButton.disabled = true;
    setStatusChip('connection', 'WebUI disconnected', 'error');
  }
  setTimeout(refresh, 650);
}
refresh();
