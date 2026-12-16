(() => {
  const $ = id => document.getElementById(id);
  let session = '', data = null, cursor = 0, duration = 0, playing = false;
  let windowStart = 0, loading = false, generation = 0, frameIndex = null, frameLoading = false, windowPending = false;
  let nextFrame = null, lastEvents = '';
  let playRevision = 0, starting = false, clockStart = 0, clockCursor = 0, lastDraw = 0, lastPerformance = '';
  const audio = new window.RecordingAudio(error => { pause(); $('audio-status').textContent=error.message; });
  let lastState;
  const logIds = ['speech', 'events'];
  const format = t => `${Math.floor(t/60)}:${(t%60).toFixed(2).padStart(5,'0')}`;
  const streams = new window.RecordingStreams(json);
  async function json(url) {
    const response = await fetch(url, {signal: AbortSignal.timeout(60000)});
    const value = await response.json(); if (!response.ok) throw new Error(value.error); return value;
  }
  function at(rows, t) {
    let lo=0, hi=rows.length;
    while(lo<hi) { const m=(lo+hi)>>1; if(rows[m][0]<=t) lo=m+1; else hi=m; }
    return lo ? rows[lo-1][1] : null;
  }
  function readings(id, values) {
    const node = $(id);
    node.replaceChildren();
    for (const [key, value] of values) {
      const row = document.createElement('div');
      const dt = document.createElement('dt'), dd = document.createElement('dd');
      dt.textContent = key;
      dd.textContent = Number.isFinite(value) && !Number.isInteger(value) ? value.toFixed(2) : String(value ?? '—');
      row.append(dt, dd);
      node.append(row);
    }
  }

  function remoteReadings(remote) {
    const arm = remote?.telemetry?.['robot.state'];
    const task = remote?.task;
    const join = (...fields) => fields.filter(Boolean).join(' · ') || null;
    readings('remote-summary', remote ? [
      ['Gateway', remote.connection],
      ['Arm feedback', join(arm?.simulated && 'SIM', arm?.stale ? 'STALE' : arm?.body?.status || 'Unavailable')],
      ['Task', join(task?.index, task?.target, task?.state)],
      ['Remote STOP', remote.stop?.state]
    ] : data?.counts.mqtt ? [['MQTT events in session', data.counts.mqtt]] : []);
  }

  function showState(state) {
    const robot = state?.robot, flex = robot?.flex_hardware, task = robot?.task;
    const chips = robot && Object.keys(robot).length ? systemStatus(robot) : {};
    readings('state', chips['arm-status'] ? [
      ['Task', task ? `${dashboardIndex(task.id)} · ${task.name}` : null], ['Phase', task?.phase],
      ['Arm', chips['arm-status'].label], ['Flex', chips['flex-connection'].label],
      ['Bend (°)', flex?.bend ?? robot.flex_theta_total_deg],
      ['Roll (°)', flex?.roll ?? (Number.isFinite(robot.flex_base_yaw) ? robot.flex_base_yaw*180/Math.PI : null)],
      ['Tracking', flex?.tracking_state], ['Camera', state.camera?.ready ? 'Ready' : 'Unavailable']
    ] : []);
    remoteReadings(state?.scrub_nurse);
  }

  async function sessions() {
    const result=await json('/api/viewer/sessions'); $('sessions').replaceChildren();
    for(const item of result.sessions) { const option=document.createElement('option'); option.value=item.id; option.textContent=item.label; $('sessions').append(option); }
    if(result.sessions.some(item=>item.id===session)) $('sessions').value=session;
    $('load').disabled=!result.sessions.length;
    $('notice').textContent=result.sessions.length ? 'Select Load to inspect a recording.' : 'No recordings found in the configured directory.';
  }
  async function loadWindow(reloadStreams = false) {
    if(!session) return;
    if(loading) { windowPending=true; return; }
    loading=true; const token=generation;
    try {
      const start=Math.max(0,Math.floor(cursor/30)*30-15);
      const result=await json(`/api/viewer/window?session=${encodeURIComponent(session)}&start=${start}&duration=60`);
      if(token!==generation) return;
      data=result;
      data.camera = result.frames.map(frame => [frame.time, frame]);
      windowStart=start; duration=result.duration_s; $('seek').max=String(duration); $('seek').disabled=false; $('play').disabled=false;
      if (reloadStreams) streams.load(session).then(() => {
        if (token === generation) { lastPerformance = ''; draw(); }
      });
      $('mute-audio').disabled=!result.has_audio;
      $('raw-camera').disabled=!result.counts.camera_frame;
      if(!playing && !starting) $('audio-status').textContent='';
      const counts = result.counts;
      readings('summary', [
        ['Duration', format(duration)], ['Session', result.ended ? 'Saved' : 'Incomplete / live'],
        ['Camera frames', counts.camera_frame || 0], ['State samples', counts.state || 0],
        ['Task events', counts.task || 0], ['Speech events', counts.llm || 0],
        ...(counts.mqtt ? [['MQTT events', counts.mqtt]] : []),
        ...(counts.mqtt_data ? [['MQTT samples', counts.mqtt_data]] : []),
        ...(counts.scrub_data ? [['Socket samples', counts.scrub_data]] : []),
        ...(counts.transport_gap ? [['Gap events', counts.transport_gap]] : []),
        ...(counts.scrub_frame ? [['Scrub-Nurse frames', counts.scrub_frame]] : []),
        ['Invalid lines', result.invalid], ['Dropped records', Object.values(result.dropped).reduce((a,b)=>a+b,0)]
      ]);
      $('notice').textContent='Loaded';
      $('sessions').title=session;
      lastEvents=null; draw();
    } catch(error) { $('notice').textContent=error.message; pause(); }
    finally { loading=false; if(windowPending){windowPending=false;loadWindow();} }
  }
  function currentTime() { return audio.active ? audio.position() : Math.min(duration,clockCursor+(performance.now()-clockStart)/1000*Number($('speed').value)); }
  function pause() {
    if(playing)cursor=currentTime();
    playing=false; starting=false; playRevision++; audio.stop(); $('play').textContent='Play';
  }
  async function play() {
    if(!data)return;
    if(cursor>=duration)cursor=0;
    const token=++playRevision;
    starting=true; $('play').textContent='Pause';
    try {
      if(data.has_audio) {
        $('audio-status').textContent='Buffering synchronized audio…';
        if(!await audio.start(session,cursor,Number($('speed').value),duration))return;
      }
      if(token!==playRevision)return;
      clockCursor=cursor;clockStart=performance.now();playing=true;starting=false;
      $('audio-status').textContent='';
      if(cursor<windowStart||cursor>windowStart+50)loadWindow();
    }catch(error){if(token===playRevision){pause();$('audio-status').textContent=error.message;}}
  }
  async function load() {
    pause(); audio.reset(); generation++; session=$('sessions').value; cursor=0; data=null; frameIndex=null;
    streams.reset();
    lastPerformance='';window.dispatchEvent(new CustomEvent('recording-performance',{detail:{state:null,history:[]}}));
    nextFrame=null; lastState=undefined; showState(null); drawScrubFrames();
    for(const id of [...logIds,'summary']) $(id).replaceChildren();
    $('clock').textContent='0:00.00 / 0:00.00'; $('seek').value='0';
    $('frame-status').textContent=''; $('audio-status').textContent='';
    $('raw-camera').disabled=true;
    $('frame').removeAttribute('src'); $('no-frame').hidden=false;
    $('no-frame').textContent='No frame at this time';
    for (const canvas of document.querySelectorAll('#motion canvas')) {
      canvas.width = 0;
      delete canvas.dataset.plot;
    }
    $('play').disabled=true; $('seek').disabled=true; $('mute-audio').disabled=true; $('notice').textContent='Loading recording index…';
    while(loading) await new Promise(resolve=>setTimeout(resolve,40));
    await loadWindow(true);
  }
  function plot(id, series) {
    const canvas = $(id);
    const width = canvas.clientWidth, height = canvas.clientHeight;
    const ratio = window.devicePixelRatio || 1;
    const end = Math.min(windowStart + 60, duration);
    const x = t => 45 + (width - 60) * (t - windowStart) / Math.max(.001, end - windowStart);
    const panel = canvas.parentElement;
    // Only the cursor moves between playback window, layout and theme changes.
    panel.style.setProperty('--cursor-left', (canvas.offsetLeft + x(cursor)) + 'px');
    const signature = [width, height, ratio, document.documentElement.dataset.theme].join('/');
    if (series.rendered === signature) return;
    series.rendered = signature;
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    const ctx = canvas.getContext('2d');
    ctx.scale(ratio, ratio);
    const style = getComputedStyle(document.documentElement);
    const fg = style.getPropertyValue('--dim'), edge = style.getPropertyValue('--edge');
    const colors = ['--indigo','--amber','--teal','--sky','--red','--text'].map(key => style.getPropertyValue(key));
    const values = series.flatMap(s => s.values.filter(([t]) => t >= windowStart).map(([,v]) => v)).filter(Number.isFinite);
    ctx.font = '11px ' + style.getPropertyValue('--ui');
    ctx.fillStyle = fg;
    if (!values.length) {
      delete canvas.dataset.plot;
      ctx.fillText('No motion samples in this window', 5, height / 2);
      return;
    }
    canvas.dataset.plot = 'true';
    panel.style.setProperty('--cursor-top', (canvas.offsetTop + 22) + 'px');
    let low = Math.min(...values), high = Math.max(...values);
    if (high - low < .1) { low -= 1; high += 1; }
    const pad = (high - low) * .08;
    low -= pad;
    high += pad;
    const y = v => height - 24 - (height - 56) * (v - low) / (high - low);
    for (let i = 0; i < 3; i++) {
      const v = low + (high - low) * i / 2;
      ctx.fillText(v.toFixed(1), 0, y(v) + 4);
      ctx.strokeStyle = edge;
      ctx.beginPath();
      ctx.moveTo(43, y(v));
      ctx.lineTo(width - 10, y(v));
      ctx.stroke();
    }
    series.forEach(({name, values}, i) => {
      ctx.strokeStyle = ctx.fillStyle = colors[i];
      ctx.fillText(name, 45 + i * (width - 50) / series.length, 14);
      ctx.beginPath();
      let last = null;
      for (const [t, v] of values) {
        if (t < windowStart || !Number.isFinite(v)) { last = null; continue; }
        if (last === null || t - last > .5) ctx.moveTo(x(t), y(v));
        else ctx.lineTo(x(t), y(v));
        last = t;
      }
      ctx.stroke();
    });
    ctx.fillStyle = fg;
    ctx.fillText(format(windowStart), 45, height - 5);
    ctx.fillText(format(end), width - 65, height - 5);
  }
  function showFrame(index) {
    nextFrame=index;
    const raw=$('raw-camera').checked, key=`${index}:${raw}`;
    if(frameLoading || key===frameIndex || index===null) return;
    frameLoading=true; const token=generation, image=new Image();
    const done=ok=>{frameLoading=false;if(token===generation && index===nextFrame && raw===$('raw-camera').checked){frameIndex=key;if(ok){$('frame').src=image.src;$('no-frame').hidden=true;}else{$('frame').removeAttribute('src');$('no-frame').hidden=false;$('no-frame').textContent=raw?'Clean image unavailable in this recording':'Frame unavailable';}}if(nextFrame!==index || raw!==$('raw-camera').checked || token!==generation)showFrame(nextFrame);};
    image.onload=()=>done(true);image.onerror=()=>done(false);
    image.src=`/api/viewer/frame?session=${encodeURIComponent(session)}&index=${index}&raw=${$('raw-camera').checked?1:0}`;
  }
  function events() {
    if ($('console').hidden) return;
    const visible=data.events.filter(e=>e.time<=cursor), signature=visible.map(e=>`${e.time}:${e.kind}:${e.data.sequence||''}`).join('|');
    if(signature===lastEvents)return;lastEvents=signature;
    for(const id of logIds) $(id).replaceChildren();
    for(const event of visible.slice(-180)) {
      const node=document.createElement('div');node.className='replay-event';node.dataset.kind=event.kind;
      const time=document.createElement('time');time.textContent=format(event.time);node.append(time,document.createTextNode(event.label));
      if(event.kind==='llm') {
        const e=event.data;
        if(e.slots){node.dataset.command=String(e.resolved||e.command==='Y');node.append(document.createTextNode(' '+JSON.stringify(e.slots)));}
        $('speech').append(node);
      } else {
        $('events').append(node);
      }
    }
    for(const id of logIds)$(id).scrollTop=$(id).scrollHeight;
  }
  function drawMotion() {
    if (!data.traces) {
      const local = data.states.map(([t, state]) => [t, state.robot || {}]);
      const jointSeries = (rows, scale) => Array.from({length: 6}, (_, i) => ({
        name: 'J' + (i + 1),
        values: rows.map(([t, angles]) => [t, Number.isFinite(angles?.[i]) ? angles[i] * scale : null])
      }));
      // Older recordings may only contain sampled remote feedback.
      const remote = data.scrub_arm?.length ? data.scrub_arm : data.states.map(([t, state]) => {
        const arm = state.scrub_nurse?.telemetry?.['robot.state'];
        return [t, !arm?.stale && arm?.body?.status === 'OK' ? arm.body.positionRad : null];
      });
      data.traces = {
        joints: jointSeries(local.map(([t,r]) => [t, r.joints_received === false ? null : r.joints_deg]), 1),
        flex: [
          {name:'Bend', values:local.map(([t,r]) => [t, r.flex_hardware?.bend ?? r.flex_theta_total_deg])},
          {name:'Roll', values:local.map(([t,r]) => [t, r.flex_hardware?.roll ??
            (Number.isFinite(r.flex_base_yaw) ? r.flex_base_yaw * 180 / Math.PI : null)])}
        ],
        'scrub-joints': jointSeries(remote, 180 / Math.PI)
      };
    }
    for (const [id, series] of Object.entries(data.traces)) plot(id, series);
  }

  function drawScrubFrames() {
    for (const channel of ['rgb', 'depth']) {
      const img = $('replay-' + channel), label = $('replay-' + channel + '-label');
      const empty = $(channel + '-empty');
      const frame = at(data?.[channel] || [], cursor);
      if (!frame || cursor - frame.time > 1) {
        img.onload = img.onerror = null;
        img.hidden = true;
        img.removeAttribute('src');
        label.textContent = '';
        empty.textContent = data ? 'No frame at this time' : 'No recording loaded';
        continue;
      }
      const url = '/api/viewer/scrub?session=' + encodeURIComponent(session) +
        '&channel=' + channel + '&index=' + frame.index;
      if (img.getAttribute('src') === url || (!img.complete && playing)) continue;
      if (!playing) {
        img.hidden = true;
        empty.textContent = 'Loading…';
        label.textContent = '';
      }
      img.onload = () => {
        img.hidden = false;
        label.textContent = (frame.simulated ? 'SIM · ' : '') + format(frame.time);
        if (!playing) drawScrubFrames();
      };
      img.onerror = () => {
        img.hidden = true;
        empty.textContent = 'Frame unavailable';
        label.textContent = '';
      };
      img.src = url;
    }
  }
  function draw() {
    drawScrubFrames();
    if(!data)return;
    $('seek').value=String(cursor);$('clock').textContent=`${format(cursor)} / ${format(duration)}`;
    const state=at(data.states,cursor);
    if (state !== lastState) {
      lastState = state;
      showState(state);
    }
    const history=(data.performance||[]).filter(([t])=>t<=cursor && t>=cursor-60);
    const latest=at(data.performance||[],cursor);
    const row=[...(data.performance||[])].reverse().find(([t])=>t<=cursor);
    const valid=latest?.status==='ready' && Number.isFinite(latest.sample_age_s) && row && cursor-row[0]+latest.sample_age_s<=5;
    const latency = streams.latency(cursor);
    const signature=`${valid}:${row?.[0]}:${windowStart}:${latency.length}:${latency.at(-1)?.ms}`;
    if(signature!==lastPerformance){
      lastPerformance=signature;
      window.dispatchEvent(new CustomEvent('recording-performance',{detail:{state:valid?latest:null,latency,
        history:history.filter(([,s])=>s.status==='ready' && s.sample_age_s<=5).map(([,s])=>s)}}));
    }
    if (!$('motion').hidden) drawMotion();
    const frame=at(data.camera,cursor);
    if(frame)showFrame(frame.index);else {
      $('frame').removeAttribute('src'); $('no-frame').hidden=false;
      $('no-frame').textContent=data.counts.camera_frame ? 'No frame at this time' : 'No camera frames recorded';
      frameIndex=null; nextFrame=null;
    }
    $('frame-status').textContent = frame ? `#${frame.index} · ${format(frame.time)}` : '';
    events();
  }
  function tick(now) {
    if(playing&&data){cursor=currentTime();if(cursor>=duration)pause();if(cursor<windowStart||cursor>windowStart+50)loadWindow();if(now-lastDraw>40){draw();lastDraw=now;}}
    requestAnimationFrame(tick);
  }
  const views = document.querySelectorAll('.replay-inspector button[aria-controls]');
  for (const button of views) {
    button.addEventListener('click', () => {
      for (const item of views) {
        item.setAttribute('aria-pressed', String(item === button));
        $(item.getAttribute('aria-controls')).hidden = item !== button;
      }
      draw();
      if (!$('console').hidden) for (const id of logIds) $(id).scrollTop = $(id).scrollHeight;
    });
  }
  $('load').addEventListener('click',load);$('refresh').addEventListener('click',async()=>{try{await sessions();if(session)await loadWindow(true);}catch(e){$('notice').textContent=e.message;}});
  $('play').addEventListener('click',()=>{if(playing||starting){pause();draw();}else play();});
  let resumeAfterSeek=false;
  $('seek').addEventListener('input',()=>{resumeAfterSeek=resumeAfterSeek||playing||starting;pause();cursor=Number($('seek').value);if(cursor<windowStart||cursor>windowStart+55)loadWindow();else draw();});
  $('seek').addEventListener('change',async()=>{await loadWindow();if(resumeAfterSeek){resumeAfterSeek=false;if(cursor<duration)play();else draw();}});
  $('speed').addEventListener('change',()=>{const resume=playing||starting;if(audio.active)cursor=audio.position();else if(playing)cursor=Math.min(duration,clockCursor+(performance.now()-clockStart)/1000*previousSpeed);playing=false;pause();previousSpeed=Number($('speed').value);if(resume)play();});
  let previousSpeed=Number($('speed').value);
  $('mute-audio').addEventListener('click',()=>{audio.mute(!audio.muted);$('mute-audio').setAttribute('aria-pressed',String(audio.muted));$('mute-audio').textContent=audio.muted?'Unmute audio':'Mute audio';});
  $('raw-camera').addEventListener('change',()=>{frameIndex=null;draw();});
  window.addEventListener('pagehide',()=>pause());
  window.addEventListener('resize',draw);new MutationObserver(draw).observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});
  sessions().catch(e=>{$('notice').textContent=e.message;});requestAnimationFrame(tick);
})();
