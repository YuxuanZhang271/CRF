// Event cursor survives temporary disconnects; partials replace their own segment.
(() => {
  const button = document.getElementById('listen');
  const status = document.getElementById('llm-status');
  const output = document.getElementById('llm-output');
  const loadTime = document.getElementById('llm-load-time');
  const trigger = document.getElementById('llm-trigger');
  const segments = new Map();
  const stops = new Map();
  const taskLabel = item => item.remote
    ? `Scrub Nurse Task ${item.task_id}` : `Task ${dashboardIndex(item.task_id)}`;
  const recognitionLabels = {audio: 'Audio', text: 'Text', llm: 'LLM'};
  let cursor = 0, generation = null, enabled = false, pending = false, serviceDisabled = false;
  let lastStateError = null, transportError = null;
  const mic = document.getElementById('mic-controls');
  const mode = document.getElementById('mic-mode');
  const primary = document.getElementById('mic-primary');
  const reference = document.getElementById('mic-reference');
  const apply = document.getElementById('mic-apply');
  const micStatus = document.getElementById('mic-status');
  let micVersion = -1, applying = false, micError = '';
  function micFields() {
    const dual = mode.value === 'dual';
    reference.parentElement.hidden = !dual;
    apply.disabled = applying || (dual && (!reference.value || primary.value === reference.value));
  }
  function populate(select, devices, selected, placeholder) {
    select.replaceChildren(new Option(placeholder, ''));
    for (const device of devices) {
      select.add(new Option(`${device.name} · ${device.host} (#${device.id})`, String(device.id)));
    }
    const match = typeof selected === 'string'
      ? devices.find(d => {
          // PortAudio accepts ordered name fragments followed by the host API.
          const name = (d.name + ' ' + d.host).toLowerCase();
          let start = 0;
          return selected.toLowerCase().trim().split(/\s+/).every(part => {
            const index = name.indexOf(part, start);
            start = index + part.length;
            return index >= 0;
          });
        })?.id : selected;
    select.value = String(match ?? '');
    if (select.selectedIndex < 0) select.value = '';
  }
  async function loadInputs(selection) {
    micVersion = selection.version;
    mic.disabled = true;
    try {
      const response = await fetch('/api/llm/microphones', {signal: AbortSignal.timeout(4000)});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      if (serviceDisabled || selection.version !== micVersion) return;
      populate(primary, result.devices, selection.primary, 'System default');
      populate(reference, result.devices, selection.reference, 'Choose reference…');
      mode.value = selection.dual ? 'dual' : 'single';
      micFields();
      mic.disabled = stopping || sessionStopped;
      micError = '';
    } catch (error) {
      micError = error.message;
      setTimeout(() => { micVersion = -1; }, 5000);
    }
  }
  mic.addEventListener('change', () => { micError = ''; micFields(); });
  apply.addEventListener('click', async () => {
    if (applying || serviceDisabled || stopping || sessionStopped) return;
    applying = true;
    mic.disabled = true;
    try {
      const response = await fetch('/api/llm/microphones', {method: 'POST',
        headers: {'Content-Type': 'application/json'}, signal: AbortSignal.timeout(4000),
        body: JSON.stringify({dual: mode.value === 'dual', primary: primary.value ? Number(primary.value) : null,
          reference: reference.value ? Number(reference.value) : null})});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      micError = '';
    } catch (error) { micError = error.message; }
    finally { applying = false; mic.disabled = serviceDisabled || stopping || sessionStopped; }
  });
  function trim() {
    while (output.childElementCount > 160) {
      const old = output.firstElementChild;
      for (const [id, node] of segments) if (node === old) segments.delete(id);
      for (const [id, node] of stops) if (node === old) stops.delete(id);
      old.remove();
    }
  }
  function message(text, level = 'info', type = 'LLM') {
    const atEnd = output.scrollHeight - output.scrollTop - output.clientHeight < 25;
    const line = document.createElement('div');
    line.className = 'llm-message'; line.dataset.level = level;
    line.textContent = `${new Date().toLocaleTimeString()} ${type} · ${text}`;
    output.append(line); trim();
    if (atEnd) output.scrollTop = output.scrollHeight;
  }
  function unavailable(error) {
    loadTime.textContent = 'Load time unavailable';
    setStatusChip('llm-status', 'Error', 'error');
    if (transportError !== error.message) {
      message(error.message, 'error');
      writeOutput('LLM', error.message, 'error');
    }
    transportError = error.message;
  }
  function render(state) {
    serviceDisabled = state.disabled === true;
    if (serviceDisabled) {
      mic.disabled = true;
      micStatus.textContent = 'Disabled';
    } else if (state.microphones) {
      if (!applying && state.microphones.version !== micVersion) loadInputs(state.microphones);
      const {status, primary_silent: silent} = state.microphones;
      micStatus.textContent = [micError || status, silent && 'No primary signal · Check mic and mute'].filter(Boolean).join(' · ');
      micStatus.dataset.warning = String(Boolean(silent || micError || status.includes('fallback')));
    }
    const last = state.last_trigger;
    trigger.textContent = last
      ? `Last voice trigger: ${recognitionLabels[last.path] || 'Unknown'} · ${taskLabel(last)}${last.task_name ? ' (' + last.task_name + ')' : ''}${last.pending ? ' · Stop acknowledgement pending' : ''}`
      : 'Last voice trigger: none';
    const loading = state.model_loading || {};
    const seconds = Number.isFinite(loading.elapsed_s) && loading.elapsed_s >= 0
      ? `${loading.elapsed_s.toFixed(1)}s` : null;
    const timingLabels = {loading: 'Loading', ready: 'Loaded in', error: 'Load failed after', cancelled: 'Load cancelled after'};
    loadTime.textContent = serviceDisabled ? 'Disabled' : seconds && timingLabels[loading.phase]
      ? `${timingLabels[loading.phase]} ${seconds}`
      : ['idle', 'loading'].includes(state.phase) ? 'Loading…' : 'Load time unavailable';
    enabled = state.enabled;
    button.setAttribute('aria-pressed', String(enabled));
    button.textContent = enabled ? 'LISTEN ●' : 'LISTEN';
    button.disabled = serviceDisabled || pending || stopping || sessionStopped;
    if (serviceDisabled) button.title = 'ASR+LLM is disabled for this session';
    const {label, tone, title} = speechStatus(state);
    setStatusChip('llm-status', label, tone);
    status.title = title;
    for (const event of state.events || []) {
      const stream = event.stream_id ?? event.generation;
      if (generation !== stream) { segments.clear(); stops.clear(); generation = stream; }
      const atEnd = output.scrollHeight - output.scrollTop - output.clientHeight < 25;
      const isStop = event.type === 'command.stop_detected' || event.type === 'command.fast_stop' ||
        (event.stop_path && ['command.dispatch', 'command.rejected', 'command.suppressed', 'mqtt.sent'].includes(event.type));
      if (isStop) {
        // Acoustic detections can share an ASR segment or precede it entirely.
        // Keep their acknowledgements separate from transcripts and later results.
        const stopKey = `${stream}:stop:${event.stop_id ?? 'segment:' + event.segment_id}`;
        let stop = stops.get(stopKey);
        if (!stop) {
          stop = document.createElement('div'); stop.className = 'llm-line';
          const text = document.createElement('span'); text.textContent = event.text || 'Stop';
          const detail = document.createElement('small'); detail.className = 'llm-detail';
          stop.append(text, detail); output.append(stop); stops.set(stopKey, stop);
        }
        const label = `${recognitionLabels[event.stop_path] || 'Unknown'} STOP`;
        stop.dataset.recognition = event.stop_path;
        if (event.type === 'command.stop_detected') stop.lastChild.textContent = `${label} · Detected`;
        if (event.type === 'command.fast_stop') {
          stop.dataset.command = 'true';
          stop.lastChild.textContent = `${label} · Task 0 requested`;
        }
        if (event.type === 'mqtt.sent') stop.lastChild.textContent = `${label} · MQTT Stop sent · Check MQTT for confirmation`;
        if (event.type === 'command.dispatch') {
          const result = event.result || {};
          stop.lastChild.textContent = result.ok
            ? `${label} · Task 0 requested · ${result.pending ? 'Stop acknowledgement pending' : 'Task 0 accepted'}`
            : `${label} · Task 0 failed: ${result.error || 'Unknown error'}`;
        }
        if (event.type === 'command.suppressed') {
          stop.dataset.command = 'false';
          stop.lastChild.textContent = `${label} · Not triggered: ${event.message}`;
        }
        if (event.type === 'command.rejected') stop.lastChild.textContent = `${label} · Task 0 failed: ${event.message}`;
      }
      const key = `${stream}:${event.segment_id}`;
      let line = segments.get(key);
      if (event.type.startsWith('transcript.')) {
        if (!line) {
          line = document.createElement('div'); line.className = 'llm-line';
          const text = document.createElement('span');
          const detail = document.createElement('small'); detail.className = 'llm-detail';
          line.append(text, detail); output.append(line); segments.set(key, line);
        }
        line.firstChild.textContent = event.text;
        line.dataset.partial = String(event.type === 'transcript.partial');
      }
      if (event.type.startsWith('command.') && !isStop && event.source !== 'acoustic_stop' && line) {
        if (event.slots) {
          line.dataset.command = String(event.command === 'Y' || event.resolved || event.clarification_required);
          const question = event.question || event.pending_question;
          line.lastChild.textContent = `LLM · ${event.status || 'Preview'} · ${Object.entries(event.slots).map(([k,v]) => `${k}=${v ?? '?'}`).join(' · ')}${question ? ' · ' + question : ''}`;
        }
        if (event.type === 'command.dispatch') line.lastChild.textContent += event.result.ok ? ` · ${taskLabel(event)} ${event.remote ? 'queued' : 'accepted'}` : ` · ${event.result.error}`;
        if (event.type === 'command.rejected' || event.type === 'command.error') line.lastChild.textContent += ' · Failed; details below';
        if (event.type === 'command.suppressed') line.lastChild.textContent += ` · ${event.message || 'Task triggering disabled'}`;
      }
      if (event.diagnostic) message(event.diagnostic, event.level, event.type);
      else if (event.type.endsWith('.error')) message(event.message || event.type, 'error', event.type);
      trim();
      if (atEnd) output.scrollTop = output.scrollHeight;
    }
    if (state.error && state.error !== lastStateError &&
        !(state.events || []).some(event => event.message === state.error && event.type.endsWith('.error'))) {
      message(state.error, 'error');
    }
    lastStateError = state.error || null;
    cursor = state.sequence;
  }
  button.addEventListener('click', async () => {
    if (serviceDisabled || pending || stopping || sessionStopped) return;
    pending = true; button.disabled = true;
    try {
      const response = await fetch('/api/llm/listen', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({enabled: !enabled}), signal: AbortSignal.timeout(4000)});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      // Poll owns the event cursor; a toggle response must not skip queued events.
      enabled = result.enabled;
      button.setAttribute('aria-pressed', String(enabled));
    } catch (error) { unavailable(error); }
    finally { pending = false; button.disabled = serviceDisabled || stopping || sessionStopped; }
  });
  async function poll() {
    try {
      const response = await fetch(`/api/llm?after=${cursor}`, {signal: AbortSignal.timeout(3000)});
      if (!response.ok) throw new Error('Speech service unavailable');
      render(await response.json());
      transportError = null;
    } catch (error) { unavailable(error); }
    if (!sessionStopped) setTimeout(poll, 200);
    else button.disabled = true;
  }
  poll();
})();
