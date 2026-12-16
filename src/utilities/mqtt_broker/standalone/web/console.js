"use strict";

const byId = (id) => document.getElementById(id);
const deviceInput = byId("device");
const actionInput = byId("action");
const targetInput = byId("target");
const sendButton = byId("send");
const filterDevice = byId("filter-device");
const filterChannel = byId("filter-channel");
const filterSearch = byId("filter-search");
const messages = byId("messages");
const packetDialog = byId("packet-dialog");
const clock = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
const entryClock = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", fractionalSecondDigits: 3, hourCycle: "h23",
});

const participants = {
  "voice-host": "语音模型",
  "broker-console": "控制台",
  "scrub-nurse": "机械臂 1",
  "arm-02": "机械臂 2",
};
const peerCards = document.querySelectorAll(".peer-state");
const presenceLabels = {waiting: "等待心跳", online: "在线", offline: "离线", unknown: "状态未知"};
const receivers = {telemetry: "上位机 / 控制台", response: "上位机 / 控制台", heartbeat: "Broker"};
const badges = {
  Data: ["遥测", "heartbeat"], Command: ["指令", "command"], Query: ["查询", "query"], Error: ["错误", "error"],
  Heartbeat: ["心跳", "heartbeat"],
  ACCEPTED: ["已受理", "accepted"], RUNNING: ["执行中", "running"],
  SUCCEEDED: ["已完成", "succeeded"], REJECTED: ["已拒绝", "rejected"],
  FAILED: ["失败", "failed"], CANCELED: ["已取消", "canceled"], UNKNOWN: ["待核实", "unknown"],
  PENDING: ["等待回包", "pending"],
};
const state = {
  options: {actions: {}, tools: {}},
  history: [],
  cursor: 0,
  brokerConnected: false,
  sending: false,
  scrubBlocked: false,
  latest: null,
};

function element(tag, className, content) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  item.textContent = content;
  return item;
}

function applyBadge(item, key, fallback) {
  const [label, style] = Object.hasOwn(badges, key) ? badges[key] : [fallback, "unknown"];
  item.className = "badge " + style;
  item.textContent = label;
  item.title = key || label;
}

function actionLabel(device, action) {
  const menu = state.options.actions[device];
  return menu && Object.hasOwn(menu, action) ? menu[action] : action;
}

function toolLabel(target) {
  return Object.hasOwn(state.options.tools, target) ? state.options.tools[target] : target;
}

function setMenu(select, entries, placeholder) {
  const items = [new Option(placeholder, "")];
  for (const [value, label] of Object.entries(entries)) {
    items.push(new Option(label, value));
  }
  select.replaceChildren(...items);
}

function updateSendButton() {
  sendButton.disabled = !state.brokerConnected || state.sending
    || (state.scrubBlocked && deviceInput.value === "scrub-nurse" && actionInput.value !== "stop")
    || !actionInput.value || (["grasp", "give"].includes(actionInput.value) && !targetInput.value);
}

function updateFields() {
  const grasp = ["grasp", "give"].includes(actionInput.value);
  byId("target-field").hidden = !grasp;
  targetInput.required = grasp;
  if (!grasp) targetInput.value = "";
  byId("command-topic").textContent = "/device/" + deviceInput.value + "/v1/command";
  updateSendButton();
}

function selectDevice() {
  setMenu(actionInput, state.options.actions[deviceInput.value] || {}, "选择动作");
  updateFields();
}

function displayPacket(entry) {
  let content = entry.raw;
  try {
    content = JSON.stringify(JSON.parse(content), null, 2);
  } catch {
    // Keep malformed or partially captured data visible for diagnosis.
  }
  byId("packet-topic").textContent = entry.topic;
  byId("packet-json").textContent = content;
  byId("copy-notice").textContent = "";
  packetDialog.showModal();
}

function renderRow(entry) {
  const row = document.createElement("tr");
  row.setAttribute("role", "row");
  row.append(element("td", "time", entryClock.format(entry.time)));

  const direction = document.createElement("td");
  const from = participants[entry.source];
  const to = receivers[entry.channel] || participants[entry.device];
  direction.append(element("span", "direction", from + " → " + to));
  direction.append(element("code", "row-topic", entry.topic));
  row.append(direction);

  const action = document.createElement("td");
  const badge = document.createElement("span");
  applyBadge(badge, entry.state || entry.type, "未识别");
  action.append(badge);
  const summary = [actionLabel(entry.device, entry.action), toolLabel(entry.target)];
  if (entry.code && entry.code !== "OK") summary.push(entry.code);
  const description = summary.filter(Boolean).join(" · ");
  if (description) action.append(element("span", "row-action", description));
  row.append(action);

  const request = element("td", "request-id", entry.requestId ? entry.requestId.slice(0, 8) : "—");
  request.title = entry.requestId;
  row.append(request);

  const detail = document.createElement("td");
  const button = element("button", "details", "详情");
  button.type = "button";
  button.addEventListener("click", () => displayPacket(entry));
  detail.append(button);
  row.append(detail);
  for (const cell of row.cells) cell.setAttribute("role", "cell");
  return row;
}

function renderTraffic() {
  const term = filterSearch.value.trim().toLowerCase();
  const visible = state.history.filter((entry) => {
    if (filterDevice.value && entry.device !== filterDevice.value && entry.source !== filterDevice.value) return false;
    if (filterChannel.value && entry.channel !== filterChannel.value) return false;
    return !term || [
      entry.topic, entry.requestId, entry.action, actionLabel(entry.device, entry.action),
      entry.target, toolLabel(entry.target), entry.state, entry.code, entry.type, participants[entry.source],
    ].some((value) => value.toLowerCase().includes(term));
  });
  const fragment = document.createDocumentFragment();
  for (const entry of visible.slice().reverse()) fragment.append(renderRow(entry));
  messages.replaceChildren(fragment);
  byId("empty").hidden = visible.length > 0;
  byId("empty").firstElementChild.textContent = state.history.length ? "没有符合条件的报文" : "等待 MQTT 报文";
  byId("message-count").textContent = visible.length + " 条报文";
}

function renderLatest(entries) {
  const latest = state.latest;
  if (!latest) return;
  for (const entry of entries) {
    if (entry.device !== latest.device || entry.requestId !== latest.requestId || entry.type !== "Response"
        || entry.retained || entry.channel !== "response" || entry.packetDevice !== latest.device
        || entry.sequenceId !== latest.sequenceId || entry.action !== latest.action) continue;
    if (entry.eventSeq > latest.eventSeq) {
      latest.eventSeq = entry.eventSeq;
      if (latest.action === "stop" && !latest.releasing && entry.state === "RUNNING" && entry.code === "RELEASING") {
        latest.releasing = true;
        latest.deadline = performance.now() + 12000;
      }
      latest.status = latest.action === "stop" && entry.state === "SUCCEEDED"
        && (entry.code !== "OK" || !entry.stopConfirmed) ? "UNKNOWN" : entry.state;
    }
  }
  if (latest.action === "stop" && ["PENDING", "ACCEPTED", "RUNNING"].includes(latest.status)
      && performance.now() >= latest.deadline) latest.status = "UNKNOWN";
  applyBadge(byId("latest-state"), latest.status, "等待回包");
  const recipient = participants[latest.device] + " · " + actionLabel(latest.device, latest.action);
  byId("latest-action").textContent = latest.target ? recipient + " · " + toolLabel(latest.target) : recipient;
  byId("latest-id").textContent = latest.requestId;
  byId("latest").hidden = false;
}

function showConnection(connected, message) {
  state.brokerConnected = connected;
  const status = byId("broker-status");
  status.classList.toggle("online", connected);
  if (status.textContent !== message) status.textContent = message;
  updateSendButton();
}

function renderPresence(peers) {
  for (const card of peerCards) {
    const peer = peers?.[card.id.slice("presence-".length)];
    const name = peer?.state || "unknown";
    const label = card.querySelector(".peer-status");
    const time = card.querySelector(".last-heartbeat");
    label.dataset.state = name;
    if (label.textContent !== presenceLabels[name]) label.textContent = presenceLabels[name];
    const stamp = peer?.lastHeartbeat;
    const received = stamp == null ? "" : "最近心跳 " + clock.format(stamp);
    time.hidden = !received;
    if (time.textContent !== received) time.textContent = received;
  }
}

function renderData(snapshot) {
  const samples = snapshot.samples || {};
  const robot = samples["robot.state"];
  const gripper = samples["robot.gripper"];
  const tools = samples["perception.instrument"];
  const hand = samples["perception.hand"];
  function show(id, label, sample, value) {
    const sim = sample?.data?.source?.kind === "simulator";
    byId(id).textContent = (sim ? "SIM · " : "") + label + " · " + (sample
      ? (sample.stale ? "已过期" : value) + " · " + clock.format(sample.time) + " · " + (sample.transport || "WebSocket")
      : "等待上报");
  }
  show("robot-state", "关节反馈", robot, robot?.body.status);
  show("gripper-state", "夹爪", gripper, (gripper?.body.command || "—") + " / " + gripper?.body.state);
  const counts = Object.entries(tools?.body.counts || {}).map(([name, n]) => toolLabel(name) + " × " + n);
  show("instrument-state", "器械", tools, tools?.body.status === "OK"
    ? counts.join("、") || "未检测到" : tools?.body.status);
  const point = hand?.body.pose?.positionM;
  show("hand-state", "右手", hand, point ? point.map(n => n.toFixed(3)).join(", ") + " m" : "无有效定位");

  const chain = snapshot.chain;
  state.scrubBlocked = Boolean(snapshot.stopPending || chain?.active);
  const warning = byId("stop-warning");
  warning.hidden = !snapshot.stopPending;
  warning.textContent = snapshot.stopStatus === "RELEASING" ? "正在等待松爪确认，其他动作已锁定。" :
    snapshot.stopStatus === "UNKNOWN" ? "停止结果待核实。连接后仅查询原请求，其他动作仍锁定。" :
    "尚未确认停稳和松爪，请单独核实机械臂状态。";
  byId("chain").hidden = !chain;
  if (chain) {
    byId("chain").textContent = "递送＋" + toolLabel(chain.target) + " · " + chain.message;
    if (state.latest?.requestId === chain.grasp && chain.step === "deliver") {
      state.latest = {device: "scrub-nurse", action: "deliver", requestId: chain.current,
        sequenceId: chain.sequence, eventSeq: 0, status: chain.active ? "PENDING" : "UNKNOWN"};
      renderLatest(state.history);
    }
  }
  updateSendButton();
}

async function poll() {
  try {
    const response = await fetch("/api/state?after=" + state.cursor);
    if (!response.ok) throw new Error("无法读取 Broker 状态");
    const snapshot = await response.json();
    byId("broker-address").textContent = snapshot.broker.address;
    showConnection(snapshot.broker.connected, snapshot.broker.message);
    renderPresence(snapshot.presence);
    if (snapshot.total < state.cursor) {
      state.cursor = 0;
      state.history = [];
      renderTraffic();
    } else if (snapshot.entries.length) {
      state.cursor = snapshot.entries.at(-1).id;
      state.history = state.history.concat(snapshot.entries).slice(-300);
      renderTraffic();
      renderLatest(snapshot.entries);
    }
    renderData(snapshot);
  } catch {
    showConnection(false, "控制台连接中断");
    renderPresence(null);
    renderData({stopPending: !byId("stop-warning").hidden});
  } finally {
    if (state.latest?.action === "stop") renderLatest([]);
    window.setTimeout(poll, 600);
  }
}

function notice(message, error = false) {
  const item = byId("form-notice");
  item.textContent = message;
  item.hidden = !message;
  item.classList.toggle("error", error);
}

let submission = 0;
async function submitCommand(event, stop = false) {
  event.preventDefault();
  if (!stop && sendButton.disabled) return;
  const id = ++submission;
  state.sending = true;
  updateSendButton();
  notice("正在提交指令");
  try {
    const response = await fetch("/api/command", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(stop ? {device: "scrub-nurse", action: "stop", target: null} : {
        device: deviceInput.value, action: actionInput.value,
        target: ["grasp", "give"].includes(actionInput.value) ? targetInput.value : null,
      }),
    });
    const result = await response.json();
    if (id !== submission) return;
    if (!response.ok) throw new Error(result.error || "发送失败");
    const packet = result.packet;
    state.latest = {
      device: packet.Device, action: packet.body.action, target: packet.body.target,
      sequenceId: packet.sequenceId, deadline: performance.now() + 4000,
      requestId: packet.data.requestId, status: result.status, eventSeq: 0,
    };
    notice(result.status === "UNKNOWN" ? "发送状态待确认，请查看对应请求的回包。" : "");
    renderLatest(state.history);
  } catch (error) {
    if (id === submission) notice(error.message, true);
  } finally {
    if (id === submission) state.sending = false;
    updateSendButton();
  }
}

for (const filter of [filterDevice, filterChannel, filterSearch]) filter.addEventListener("input", renderTraffic);
deviceInput.addEventListener("change", selectDevice);
actionInput.addEventListener("change", updateFields);
targetInput.addEventListener("change", updateSendButton);
byId("stop").addEventListener("click", event => submitCommand(event, true));
byId("command-form").addEventListener("submit", submitCommand);
byId("copy-packet").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(byId("packet-json").textContent);
    byId("copy-notice").textContent = "已复制";
  } catch {
    byId("copy-notice").textContent = "可选中报文文本后复制";
  }
});

fetch("/api/options").then((response) => response.json()).then((options) => {
  state.options = options;
  setMenu(targetInput, options.tools, "选择器械");
  selectDevice();
  renderTraffic();
}).catch(() => notice("无法加载动作选项，请刷新页面。", true));
poll();
