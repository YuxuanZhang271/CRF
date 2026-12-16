(() => {
  const $ = id => document.getElementById(id);
  let session = '', data = null, cursor = 0, duration = 0, playing = false;
  let windowStart = 0, loading = false, generation = 0, frameIndex = null, frameLoading = false, windowPending = false;
  let nextFrame = null, lastEvents = '';
  let playRevision = 0, starting = false, clockStart = 0, clockCursor = 0, lastDraw = 0, lastPerformance = '';
  const audio = new window.RecordingAudio(error => { pause(); $('audio-status').textContent=error.message; });
  let lastState;
  const logIds = ['speech', 'events', 'mqtt-events'];
  const format = t => `${Math.floor(t/60)}:${(t%60).toFixed(2).padStart(5,'0')}`;
  async function json(url) {
    const response = await fetch(url, {signal: AbortSignal.timeout(20000)});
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

  function chip(id, status) {
    const node = $(id);
    node.querySelector('dd').textContent = status?.label ?? '—';
    node.dataset.tone = status?.tone || '';
    node.title = status?.title || '';
  }

  function remoteReadings(remote) {
    const streams = remote?.telemetry || {};
    const arm = streams['robot.state'], grip = streams['robot.gripper'];
    const tools = streams['perception.instrument'], hand = streams['perception.hand'];
    const feedback = arm?.stale ? 'STALE' : arm?.body?.status;
    const simulated = Object.values(streams).some(sample => sample.simulated);
    const task = remote?.task, stop = remote?.stop;
    const age = seconds => Number.isFinite(seconds) ? seconds.toFixed(2) + ' s' : null;
    const join = (...fields) => fields.filter(Boolean).join(' · ') || null;
    const gateway = remote?.connection;
    chip('replay-gateway', {label: gateway, tone: gateway === 'Online' ? 'ok' : gateway ? 'warning' : ''});
    $('feedback-panel').hidden = !Object.keys(streams).length;
    $('mqtt-panel').hidden = !data?.counts.mqtt;
    $('remote-status').dataset.level = simulated ? 'warning' : '';
    $('remote-status').textContent = simulated ? 'Includes simulated telemetry.' :
      remote ? 'Values and ages at the recorded sample.' :
      data?.counts.mqtt ? 'MQTT events only. No recorded arm feedback.' : 'No Scrub-Nurse sample at this time.';
    const summary = remote ? [
      ['Gateway', gateway], ['Arm feedback', join(arm?.simulated && 'SIM', feedback || 'Unavailable')],
      ['Task', join(task?.index, task?.target, task?.state)],
      ['Remote STOP', stop?.state]
    ] : [];
    readings('remote-summary', !remote && data?.counts.mqtt ? [['MQTT events in session', data.counts.mqtt]] : summary);
    readings('remote-task', remote ? [
      ...summary, ['Heartbeat age', age(remote.heartbeat_age_s)], ['Event gaps', remote.event_gaps],
      ['Task result', join(task?.code, task?.outcome, task?.message)],
      ['STOP message', stop?.message]
    ] : []);
    $('remote-task').hidden = !remote;
    if ($('feedback-panel').hidden) return;

    const joints = feedback === 'OK' ? arm.body : null;
    const number = value => Number.isFinite(value) ? value.toFixed(3) : '—';
    const counts = tools?.body?.counts;
    readings('remote-arm', [
      ['Sample age', age(arm?.age_s)],
      ...(joints ? Array.from({length: 6}, (_, i) => [`J${i+1}`,
        `${number(joints.positionRad?.[i])} rad · ${number(joints.velocityRadS?.[i])} rad/s`]) : []),
      ['Gripper', join(grip?.body?.command, grip?.body?.state)], ['Gripper age', age(grip?.age_s)]
    ]);
    readings('remote-perception', [
      ['Detection', tools?.body?.status],
      ['Instruments', counts ? Object.entries(counts).map(([name, n]) =>
        name.replaceAll('_', ' ') + ' × ' + n).join(', ') || 'None' : null],
      ['Detection age', age(tools?.age_s)],
      ['Hand', hand?.stale ? 'STALE' : hand?.body && join(hand.body.visible ? 'Visible' : 'Not visible', hand.body.phase)],
      ['Hand age', age(hand?.age_s)]
    ]);
  }

  function showState(state) {
    const robot = state?.robot, flex = robot?.flex_hardware, task = robot?.task;
    const chips = robot && Object.keys(robot).length ? systemStatus(robot) : {};
    chip('replay-arm', chips['arm-status']);
    chip('replay-flex', chips['flex-connection']);
    chip('replay-motion', chips['motion-status']);
    chip('replay-task', task && taskStatus(task));
    chip('replay-llm', state?.llm && speechStatus(state.llm));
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
  async function loadWindow() {
    if(!session) return;
    if(loading) { windowPending=true; return; }
    loading=true; const token=generation;
    try {
      const start=Math.max(0,Math.floor(cursor/30)*30-15);
      const result=await json(`/api/viewer/window?session=${encodeURIComponent(session)}&start=${start}&duration=60`);
      if(token!==generation) return;
      data=result; windowStart=start; duration=result.duration_s; $('seek').max=String(duration); $('seek').disabled=false; $('play').disabled=false;
      $('mute-audio').disabled=!result.has_audio;
      $('raw-camera').disabled=!result.counts.camera_frame;
      if(!playing && !starting) $('audio-status').textContent=result.has_audio?'Microphone audio follows playback automatically. Gaps play as silence.':'No microphone audio in this recording.';
      const counts = result.counts;
      readings('summary', [
        ['Duration', format(duration)], ['Session', result.ended ? 'Saved' : 'Incomplete / live'],
        ['Camera frames', counts.camera_frame || 0], ['State samples', counts.state || 0],
        ['Task events', counts.task || 0], ['Speech events', counts.llm || 0],
        ...(counts.mqtt ? [['MQTT events', counts.mqtt]] : []),
        ...(counts.scrub_frame ? [['Scrub-Nurse frames', counts.scrub_frame]] : []),
        ['Invalid lines', result.invalid], ['Dropped records', Object.values(result.dropped).reduce((a,b)=>a+b,0)]
      ]);
      $('notice').textContent=`Loaded · ${session}`;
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
      $('audio-status').textContent=data.has_audio?'Microphone audio synchronized · gaps play as silence.':'No microphone audio in this recording.';
      if(cursor<windowStart||cursor>windowStart+50)loadWindow();
    }catch(error){if(token===playRevision){pause();$('audio-status').textContent=error.message;}}
  }
  async function load() {
    pause(); audio.reset(); generation++; session=$('sessions').value; cursor=0; data=null; frameIndex=null;
    lastPerformance='';window.dispatchEvent(new CustomEvent('recording-performance',{detail:{state:null,history:[]}}));
    nextFrame=null; lastState=undefined; showState(null); drawScrubFrames();
    for(const id of [...logIds,'summary']) $(id).replaceChildren();
    $('clock').textContent='0:00.00 / 0:00.00'; $('seek').value='0';
    $('frame-status').textContent=''; $('audio-status').textContent='';
    $('raw-camera').disabled=true;
    $('frame').removeAttribute('src'); $('no-frame').hidden=false;
    $('no-frame').textContent='No frame at this time';
    for (const id of ['joints','flex','tendons']) $(id).width=0;
    $('play').disabled=true; $('seek').disabled=true; $('mute-audio').disabled=true; $('notice').textContent='Loading recording index…';
    while(loading) await new Promise(resolve=>setTimeout(resolve,40));
    await loadWindow();
  }
  function plot(id,title,series) {
    const canvas=$(id), ctx=canvas.getContext('2d'), ratio=window.devicePixelRatio||1;
    const width=canvas.clientWidth, height=canvas.clientHeight||160; canvas.width=width*ratio; canvas.height=height*ratio; ctx.scale(ratio,ratio);
    const style=getComputedStyle(document.documentElement), fg=style.getPropertyValue('--dim'), edge=style.getPropertyValue('--edge');
    const colors=['--indigo','--amber','--teal','--sky','--red','--text'].map(key=>style.getPropertyValue(key));
    const values=series.flatMap(s=>s.values.map(v=>v[1])).filter(Number.isFinite);
    let low=values.length?Math.min(...values):0, high=values.length?Math.max(...values):1;
    if(high-low<.1){low-=1;high+=1;} const pad=(high-low)*.08; low-=pad;high+=pad;
    const x=t=>45+(width-60)*(t-windowStart)/60, y=v=>height-24-(height-72)*(v-low)/(high-low);
    ctx.font='11px '+style.getPropertyValue('--ui');ctx.fillStyle=fg;ctx.fillText(title,5,13);
    for(let i=0;i<3;i++){const v=low+(high-low)*i/2;ctx.fillText(v.toFixed(1),0,y(v)+4);ctx.strokeStyle=edge;ctx.beginPath();ctx.moveTo(43,y(v));ctx.lineTo(width-10,y(v));ctx.stroke();}
    series.forEach((s,i)=>{ctx.strokeStyle=colors[i%colors.length];ctx.beginPath();let open=false;for(const [t,v]of s.values){if(!Number.isFinite(v)){open=false;continue;}if(!open){ctx.moveTo(x(t),y(v));open=true;}else ctx.lineTo(x(t),y(v));}ctx.stroke();ctx.fillStyle=colors[i%colors.length];ctx.fillText(s.name,45+i*(width-50)/series.length,30);});
    ctx.strokeStyle=colors[0];ctx.setLineDash([3,3]);ctx.beginPath();ctx.moveTo(x(cursor),38);ctx.lineTo(x(cursor),height-24);ctx.stroke();ctx.setLineDash([]);
    ctx.fillStyle=fg;ctx.fillText(format(windowStart),45,height-5);ctx.fillText(format(windowStart+60),width-65,height-5);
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
        if(event.kind==='mqtt') $('mqtt-events').append(node.cloneNode(true));
        $('events').append(node);
      }
    }
    for(const id of logIds)$(id).scrollTop=$(id).scrollHeight;
  }
  function drawMotion() {
    const value=(s,key,index)=>{const r=s.robot||{},f=r.flex_hardware||{};if(key==='bend')return f.bend??r.flex_theta_total_deg;if(key==='roll')return f.roll??(Number.isFinite(r.flex_base_yaw)?r.flex_base_yaw*180/Math.PI:null);if(key==='tendon'){const t=f.tendons??r.tendons;return Array.isArray(t)?t[index]:t?.[['R','G','B','Y'][index]]?.[0];}return r[key]?.[index];};
    const series=(name,key,index)=>({name,values:data.states.map(([t,s])=>[t,value(s,key,index)])});
    plot('joints','UR5 · degrees',Array.from({length:6},(_,i)=>series(`J${i+1}`,'joints_deg',i)));
    plot('flex','Flex · degrees',[series('bend','bend'),series('roll','roll')]);
    plot('tendons','Tendons · mm',Array.from({length:4},(_,i)=>series(`T${i+1}`,'tendon',i)));
  }
  function drawScrubFrames() {
    const visible = !$('scrub').hidden && Boolean(data?.counts.scrub_frame);
    $('scrub-media').hidden = !visible;
    for (const channel of ['rgb', 'depth']) {
      const img = $('replay-' + channel);
      const frame = visible ? at(data[channel] || [], cursor) : null;
      const label = $('replay-' + channel + '-label');
      if (!frame || cursor - frame.time > 1) {
        img.onload = img.onerror = null;
        img.hidden = true;
        img.removeAttribute('src');
        label.removeAttribute('title');
        label.textContent = channel.toUpperCase() + ' unavailable';
        continue;
      }
      const url = '/api/viewer/scrub?session=' + encodeURIComponent(session) +
        '&channel=' + channel + '&index=' + frame.index;
      if (img.getAttribute('src') === url) continue;
      // Bound requests during playback, but let a paused seek supersede a pending frame.
      if (!img.complete && playing) continue;
      if (!playing) {
        img.hidden = true;
        label.textContent = channel.toUpperCase() + ' loading…';
        label.removeAttribute('title');
      }
      img.onload = () => {
        img.hidden = false;
        label.textContent = (frame.simulated ? 'SIM · ' : '') + channel.toUpperCase() + ' · ' + format(frame.time);
        label.title = 'Pair ' + frame.pair;
        if (!playing) drawScrubFrames();
      };
      img.onerror = () => {
        img.hidden = true;
        label.textContent = channel.toUpperCase() + ' unavailable';
        label.removeAttribute('title');
        if (!playing) drawScrubFrames();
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
    const signature=`${valid}:${row?.[0]}:${windowStart}`;
    if(signature!==lastPerformance){
      lastPerformance=signature;
      window.dispatchEvent(new CustomEvent('recording-performance',{detail:{state:valid?latest:null,
        history:history.filter(([,s])=>s.status==='ready' && s.sample_age_s<=5).map(([,s])=>s)}}));
    }
    if (!$('motion').hidden) drawMotion();
    const frame=at(data.frames.map(f=>[f.time,f]),cursor);
    if(frame)showFrame(frame.index);else {
      $('frame').removeAttribute('src'); $('no-frame').hidden=false;
      $('no-frame').textContent=data.counts.camera_frame ? 'No frame at this time' : 'No camera frames recorded';
      frameIndex=null; nextFrame=null;
    }
    const yolo=at(data.yolo,cursor);$('frame-status').textContent=frame?`Frame ${frame.index} · ${format(frame.time)} · ${yolo?.detections?.length??0} detections`: '';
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
      drawScrubFrames();
      if (data && !$('motion').hidden) drawMotion();
      $('mqtt-events').scrollTop = $('mqtt-events').scrollHeight;
    });
  }
  $('load').addEventListener('click',load);$('refresh').addEventListener('click',async()=>{try{await sessions();if(session)await loadWindow();}catch(e){$('notice').textContent=e.message;}});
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
