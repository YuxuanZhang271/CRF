// Fetch session-wide totals and recorded latency once, independently of playback windows.
window.RecordingStreams = function (json) {
  const table = document.getElementById('stream-table');
  const notice = document.getElementById('stream-notice');
  let version = 0, replies = [];

  this.reset = () => {
    version++;
    replies = [];
    table.hidden = true;
    table.tBodies[0].replaceChildren();
    notice.hidden = false;
    notice.textContent = 'Loading stream totals…';
  };

  this.load = async session => {
    this.reset();
    const token = version;
    try {
      const info = await json('/api/viewer/streams?' + new URLSearchParams({session, summary: 1}));
      if (token !== version) return;
      replies = info.latency;
      const body = table.tBodies[0];
      let group = '';
      for (const [key, stats] of Object.entries(info.streams)) {
        const [transport, name] = key.split('/');
        if (transport !== group) {
          group = transport;
          const header = document.createElement('th');
          header.colSpan = 4;
          header.textContent = group;
          body.insertRow().append(header);
        }
        const row = body.insertRow();
        row.insertCell().textContent = name;
        for (const field of ['count', 'missing', 'dropped']) {
          const cell = row.insertCell();
          cell.textContent = stats[field]?.toLocaleString('en-US') ?? '—';
          cell.dataset.loss = String(field !== 'count' && stats[field] > 0);
        }
      }
      table.hidden = !body.rows.length;
      notice.hidden = !table.hidden;
      notice.textContent = 'No streams recorded.';
    } catch (error) {
      if (token === version) notice.textContent = error.message;
    }
  };

  this.latency = cursor => replies.filter(([t]) => t <= cursor && cursor - t < 60)
    .map(([t, ms]) => ({ms, age_s: cursor - t}));
};
