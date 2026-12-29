# Ubuntu 部署指南｜重启 Scrub Nurse 网关后解除旧 STOP 阻塞

**适用范围**　Ubuntu、ROS 2 Humble、已部署新版 Scrub Nurse 的 `sn_mqtt` 网关。本文按 CRF 基线 `80af0ce` 的目录和代码说明。部署前请核对文件内容，单独检出该基线不会获得本次修复。

**最小改动**　修改 [journal.py](updates/src/sn_mqtt/sn_mqtt/journal.py) 和 [mqtt_bridge.py](updates/src/sn_mqtt/sn_mqtt/mqtt_bridge.py)，同步到正在使用的工作区，重新构建 `sn_mqtt`，重启网关进程。无需更改 `sn_control`、消息接口、相机、模型、Broker 配置或数据库结构。无需删除 SQLite 文件。

> **操作前须确认机械臂和夹爪的实际状态。** 网关重启只结束旧会话的指令阻塞，无法证明机械臂已停稳、控制器已取消动作或夹爪已松开。请勿用重启代替现场停止操作。不要用真实 STOP、Reset、Grab、Give 验证安装。新版 STOP 可能松爪，测试模式也可能驱动机械臂。

## 1. 预期行为

| 事件 | 更新后的行为 |
|---|---|
| 本次运行收到 STOP | 优先处理。等待停稳和松爪确认期间，普通动作仍会被拒绝为 `STOPPING` |
| 本次 STOP 超时或未确认 | 保持本次运行的阻塞，仍接受匹配的迟到确认 |
| MQTT 重连、Broker 重启或只重启 Windows | 如果 Ubuntu 网关进程还在运行，其 STOP 状态继续有效 |
| Ubuntu 网关进程重新启动 | 从空的活动 STOP 集合开始。旧 STOP 不再阻止新的独立请求 |
| 查询旧的未完成 STOP 或原样重发同一请求 | 返回 `UNKNOWN / STOP_SESSION_ENDED`。不再次执行 STOP，也不报告成功 |
| 收到上一次运行的 ROS 停止回执 | 忽略。旧回执不能解除当前 STOP |
| 旧的普通任务结果不确定 | 沿用原有的任务处理逻辑。不会自动恢复 Give 或重发运动指令 |

**两端配合**　已更新的 Windows Dashboard、Voice Only 和独立 Console 会在收到请求 ID、序列号和事件序号均符合要求的 `STOP_SESSION_ENDED` 回包后，结束对该 STOP 的等待。仅凭心跳、超时、断线或 `NOT_FOUND` 不解除等待。旧版 Windows 客户端可能继续阻止操作，请同步使用本次更新的 Windows 代码。其他任务的独立阻塞仍有效。

## 2. 找到实际工作区并备份

以下命令使用 Bash，默认仓库为 `~/CRF`。如有自定义路径，请调整变量。各段在同一终端依次执行，**遇到非预期错误先停止**。

| 位置 | 用途 |
|---|---|
| `src/scrub_nurse_robo/updates/src/sn_mqtt` | 持久维护的新版源码，先在这里合并修改 |
| `src/scrub_nurse_robo/updated_ws/src/sn_mqtt` | Ubuntu 实际参与构建的包，必须同步 |
| `src/scrub_nurse_robo/updated_ws/install` | 运行时加载的构建产物，避免手动编辑 |
| `src/scrub_nurse_robo/ros2_ws/src` | 保留的原始版本，保持不变 |

如果 Ubuntu 上已经单独部署了同版 ROS 工作区，可将 `WS` 指向该工作区，再设置 `PKG="$WS/src/sn_mqtt"`。如果只有原始版，或根本没有 `updated_ws`，请先按[新版工作区指南](README.md#updated-workspace)完成工作区准备和首次完整构建。生成脚本不会覆盖已有工作区，增量更新无需重新生成。

```bash
ROOT="$HOME/CRF"
BASE="$ROOT/src/scrub_nurse_robo"
SRC="$BASE/updates/src/sn_mqtt"
WS="$BASE/updated_ws"
PKG="$WS/src/sn_mqtt"
export SN_WORKSPACE_DIR="$WS"
source /opt/ros/humble/setup.bash
source "$WS/install/setup.bash"
ros2 pkg prefix sn_mqtt
ros2 node list | grep -Fx '/sn_mqtt_bridge'
```

包前缀应在目标工作区的 `install` 下。若使用命名空间，请用实际节点名。网关已停止时查不到该节点是正常现象。若网关仍在线，先记录实际数据库路径，便于后续只读检查。

```bash
ros2 param get /sn_mqtt_bridge journal_path
```

待设备处于可维护状态后，按现场流程停掉原网关，确认没有自动拉起的同名实例。由整套 launch 管理时，按原来的停机流程处理，避免并行启动第二个网关。备份当前工作区文件，保存输出的备份路径。

```bash
BACKUP="$(mktemp -d "$HOME/sn-mqtt-before-restart-fix.XXXXXXXX")"
printf 'Backup: %s\n' "$BACKUP"
files=(sn_mqtt/journal.py sn_mqtt/mqtt_bridge.py test/test_live.py)
(cd "$PKG" && cp --parents -- "${files[@]}" "$BACKUP/")
```

如需手工修改 `$SRC`，也先保存该目录中尚未提交的本地改动。若现场未部署测试文件，可从 `files` 中移除 `test/test_live.py`，并在第 5 节使用临时数据库检查。

## 3. 合并源码

### 方式 A · 已收到更新后的文件

从 Windows 当前工作区的 `D:\CRF\src\scrub_nurse_robo\updates\src\sn_mqtt\` 取得以下文件。使用现有的代码同步方式传到 Ubuntu 的 `$SRC`，保留相对路径。若 Ubuntu 已同步到相同内容，直接进行第 4 节。

| 相对路径 | 是否必须 | 修改内容 |
|---|---|---|
| `sn_mqtt/journal.py` | 是 | 启动时把未完成 STOP 标记为旧会话，保留请求 ID |
| `sn_mqtt/mqtt_bridge.py` | 是 | 仅在进程内维护活动 STOP，过滤旧 ROS 回执 |
| [test/test_live.py](updates/src/sn_mqtt/test/test_live.py) | 建议 | 新增四种重启前状态的回归测试 |
| [README.md](updates/src/sn_mqtt/README.md) | 可选 | 包内行为说明 |

### 方式 B · 仅收到本文，手工修改两份 Python 文件

以下文件路径均相对 `$SRC`。现场已有定制时，逐处合并对应逻辑。若使用独立 ROS 工作区且没有更新层，直接修改备份后的 `$PKG`，跳过第 4 节的复制步骤。

#### 3.1 修改 `sn_mqtt/journal.py`

在 `class Journal` 中，用以下内容替换整个 `restore_unfinished_requests()`。删除原来的 `unconfirmed_stops()` 方法，保留后面的 `close()`。

```python
    def restore_unfinished_requests(self):
        pending = self.db.execute(
            "SELECT id, command, reply, state FROM requests "
            "WHERE state IN ('PENDING', 'ACCEPTED', 'RUNNING', 'UNKNOWN')"
        ).fetchall()
        for key, raw, event, state in pending:
            command = json.loads(raw)
            previous = json.loads(event) if event is not None else None
            if command['body']['action'] == 'stop':
                # Include UNKNOWN rows from older gateways. Keep the ID for deduplication
                # and advance eventSeq only once, even across repeated restarts.
                if previous and previous['body']['code'] == 'STOP_SESSION_ENDED':
                    continue
                self.save_event(key, command, previous, 'UNKNOWN', 'STOP_SESSION_ENDED',
                                '网关已重启，上次停止结果未确认，请核实机械臂和夹爪状态')
            elif state != 'UNKNOWN':
                self.save_event(key, command, previous, 'UNKNOWN', 'OUTCOME_UNKNOWN',
                                '网关重启，等待本机执行结果')
```

原先在重启时转为 `UNKNOWN` 的旧 STOP 也会得到处理。数据库仍保留原始请求及请求 ID，最新回包更新为 `UNKNOWN / STOP_SESSION_ENDED`，事件序号前进一次。重复重启不再推进该序号。已确认成功的 STOP 保持原结果。

#### 3.2 修改 `sn_mqtt/mqtt_bridge.py`

**第一处**　在 `MqttBridge.__init__()` 中，找到初始化 `heartbeat_sequence` 的位置。将其后到 `self.fallback_halt` 之前的初始化改成下列形式。移除旧的 `self.stops = self.journal.unconfirmed_stops()` 以及重复的字段初始化。

```python
        self.heartbeat_sequence = 0
        self._start_session(journal_path)
        self.incoming = Queue(maxsize=64)
        self.priority = SimpleQueue()
```

**第二处**　在类内、`on_socket_open()` 之前增加以下方法。只在构造网关实例时调用一次，不能放进 `on_connect()` 或心跳处理函数。

```python
    def _start_session(self, journal_path):
        # Only STOPs accepted by this gateway process can block its commands.
        # MQTT reconnects reuse this session.
        self.journal = Journal(journal_path)
        self.inflight = None
        self.stops = {}
        self.stop_cutoff = -1.
```

**第三处**　在 `on_arm_event()` 中，找到判断 `stop` 的语句，在计算 `releasing` 前增加请求 ID 检查。对应片段如下。

```python
        stop = command['body']['action'] == 'stop'
        if stop and event.request_id not in self.stops:
            # TRANSIENT_LOCAL may replay old controller events after a restart.
            # An old acknowledgement must never clear a current STOP.
            return
        releasing = stop and event.state == 'RUNNING' and event.code == 'RELEASING'
```

ROS 的 `TRANSIENT_LOCAL` 订阅可能在网关重启后收到旧事件。这里的检查防止旧事件再次写入活动 STOP 或清除当前未确认的 STOP。保留 `handle_message()` 中的 `self.stops` 和 `stop_cutoff` 判断，以及原有超时和停稳、松爪确认逻辑。

**测试同步**　如果没有新版测试文件，手动修改运行逻辑后请使用第 5 节的临时数据库检查。旧测试调用了已删除的 `unconfirmed_stops()`，不能用旧版本判断本次修复是否生效。

## 4. 同步并重新构建

先逐个对比，`diff` 发现差异时返回 1 属正常情况。若发现现场专用逻辑，先合并到更新层，避免整文件复制覆盖这些改动。只有两份 Python 文件时，请先将 `files` 改为 `files=(sn_mqtt/journal.py sn_mqtt/mqtt_bridge.py)`。

```bash
for f in "${files[@]}"; do
    diff -u "$PKG/$f" "$SRC/$f"
done
```

确认差异后，将更新层同步到已有工作区。独立工作区直接编辑过 `$PKG` 的情况跳过本段。

```bash
(
    set -e
    for f in "${files[@]}"; do
        cp -- "$SRC/$f" "$PKG/$f"
        cmp "$SRC/$f" "$PKG/$f"
    done
)
```

以下命令适用于已有依赖和构建产物的工作区。示例沿用仓库默认的独立安装布局。如果现有工作区使用 `--merge-install` 或 `--symlink-install`，请保留原构建选项。

```bash
cd "$WS"
python3 -m py_compile "$PKG/sn_mqtt/journal.py" "$PKG/sn_mqtt/mqtt_bridge.py"
colcon build --packages-select sn_mqtt
source "$WS/install/setup.bash"
ros2 pkg prefix sn_mqtt
```

确认构建成功后，从工作区根目录检查 **Python 实际导入的文件**。脚本会比较安装版本和源码，能发现终端仍引用旧安装目录的情况。它不会创建 ROS 节点。

```bash
python3 - <<'PY'
import os
from pathlib import Path
from sn_mqtt import journal, mqtt_bridge

ws = Path(os.environ['SN_WORKSPACE_DIR']).resolve()
for module in (journal, mqtt_bridge):
    loaded = Path(module.__file__).resolve()
    source = ws / 'src/sn_mqtt/sn_mqtt' / loaded.name
    print(loaded)
    assert ws in loaded.parents, 'Loaded a different workspace'
    assert loaded.read_bytes() == source.read_bytes(), 'Installed source is stale'
assert hasattr(mqtt_bridge.MqttBridge, '_start_session')
assert not hasattr(journal.Journal, 'unconfirmed_stops')
print('Installed gateway code OK')
PY
```

## 5. 离线验证

全程无需连接 MQTT Broker、启动机械臂或发布动作。先完成本节，再恢复现场服务。

### 5.1 临时数据库检查

使用安装后的 `Journal`，在临时目录中创建测试数据库。覆盖旧版本留下的四种状态，并检查第二次重启不会重复改写回包。

```bash
python3 - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from sn_mqtt.journal import Journal

with TemporaryDirectory() as temp:
    for state in ('PENDING', 'ACCEPTED', 'RUNNING', 'UNKNOWN'):
        path = Path(temp) / (state + '.sqlite3')
        key = str(uuid4())
        cmd = dict(Device='scrub-nurse', type='Command', timestamp=1, sequenceId=8,
                   data=dict(requestId=key, ttlMs=5000),
                   body=dict(action='stop', target=None))
        db = Journal(path)
        db.remember_stop(key, cmd)
        if state != 'PENDING':
            code = 'STOP_UNCONFIRMED' if state == 'UNKNOWN' else 'OK'
            db.save_event(key, cmd, None, state, code, '')
        db.close()

        db = Journal(path)
        saved, event = db.get(key)
        assert saved == cmd
        body = event['body']
        assert (body['state'], body['code']) == ('UNKNOWN', 'STOP_SESSION_ENDED')
        assert body['eventSeq'] == (1 if state == 'PENDING' else 2)
        assert body['result'] == {}
        db.close()

        db = Journal(path)
        assert db.get(key)[1] == event
        db.close()
        print(state, 'OK')
PY
```

应看到 `PENDING OK`、`ACCEPTED OK`、`RUNNING OK`、`UNKNOWN OK`。此项只检查数据库恢复逻辑。

### 5.2 网关回归测试

已同步新版 `test/test_live.py` 时，在已加载 ROS 2 环境的终端执行。测试使用模拟发布器和临时数据库，依赖 ROS 消息包及 `python3-pytest`。

```bash
cd "$WS"
python3 -m pytest -q "$PKG/test/test_live.py" -k 'test_stop_is_scoped_to_gateway_process'
python3 -m pytest -q "$PKG/test/test_live.py"
```

第一条应有 **4 项通过**，第二条应无失败。重点核对旧 STOP 重发不会下发到控制器、新请求能进入模拟发布器、旧回执不能清除新的 STOP，以及同一次运行内的未确认 STOP 仍会阻止动作。

## 6. 恢复运行与验收

1. 按[原部署启动方式](../../README.md#ubuntu-scrub-nurse)恢复服务。沿用现场的 IP、认证、运行模式和其他参数。整套 `sn_bringup` 的 `full_system.launch.py` 默认启用 `start_mqtt:=true`，此时不要另起 `ros2 run sn_mqtt mqtt_bridge`。如果使用服务管理器，请确认服务加载了本次构建的工作区。
2. 使用下面的只读命令，确认目标节点、数据库路径和工作区。系统中应只有一个负责该设备的网关。若使用命名空间，请替换节点名。
3. 查看 Windows 端已有的 MQTT 日志或录制。此前有未完成 STOP 且客户端仍在查询时，应看到匹配的 `UNKNOWN / STOP_SESSION_ENDED`。若没有未完成的 STOP，不会主动产生这条回包。
4. 确认没有自动补发旧动作。恢复任何实体运动前，单独核实现场机械臂、控制器和夹爪状态。

```bash
ros2 pkg prefix sn_mqtt
ros2 node list | grep -Fx '/sn_mqtt_bridge'
ros2 param get /sn_mqtt_bridge journal_path
```

**可选的只读检查**　使用运行网关的同一用户。默认 SQLite 文件为 `~/.ros/sn_mqtt/scrub-nurse.sqlite3`。若上面查到其他路径，请调整 `DB`。以下脚本以只读方式打开数据库，不会调用 `Journal` 的启动恢复逻辑。

```bash
DB="$HOME/.ros/sn_mqtt/scrub-nurse.sqlite3"
python3 - "$DB" <<'PY'
import json, sqlite3, sys
from pathlib import Path

path = Path(sys.argv[1]).expanduser().resolve(strict=True)
db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
count = 0
for key, raw, state, reply in db.execute(
        'SELECT id, command, state, reply FROM requests ORDER BY rowid DESC'):
    if json.loads(raw)['body']['action'] != 'stop':
        continue
    body = json.loads(reply)['body'] if reply else {}
    print(key, state, body.get('code'), body.get('eventSeq'))
    count += 1
    if count == 10:
        break
db.close()
PY
```

历史记录中的 `UNKNOWN STOP_SESSION_ENDED` 属于预期结果。SQLite 中的 `UNKNOWN` 数量不能用于判断当前活动 STOP 数量。**不要删除数据库或将记录手动改成 `SUCCEEDED`。**

## 7. 故障排查与回滚

| 现象 | 优先检查 |
|---|---|
| 构建成功但行为没变 | 检查 `$SRC` 是否已同步到 `$PKG`，运行第 4 节导入检查，确认真实服务进程已重启 |
| `Journal` 缺少 `unconfirmed_stops` | 旧网关或旧测试与新 `journal.py` 混用。同步两份运行文件及对应测试 |
| 新请求仍返回 `REJECTED / STOPPING` | 检查本次运行是否收到新的 STOP、请求是否在 STOP 之前入队、是否有旧网关实例。保留当前停止保护 |
| Windows 按钮仍不可用 | 检查客户端版本、匹配的查询回包、心跳、其他待处理任务及本地停止状态。旧 STOP 结束不能解除其他任务的独立限制 |
| `NOT_FOUND` 或查不到旧记录 | 核对运行用户、设备名、`journal_path` 和工作区。不要将缺少记录视为已确认停稳 |

**回滚**　先按现场流程停止网关。确认 `BACKUP`、`PKG`、`WS` 和 `files` 与备份时一致。新终端需先恢复这些变量并加载 ROS 环境。仅还原本次修改的文件，使用原有选项重新构建。

```bash
(
    set -e
    for f in "${files[@]}"; do
        test -f "$BACKUP/$f"
    done
    for f in "${files[@]}"; do
        cp -- "$BACKUP/$f" "$PKG/$f"
    done
    cd "$WS"
    colcon build --packages-select sn_mqtt
)
source "$WS/install/setup.bash"
```

若还需回退持久源码，使用修改前保存的版本还原 `$SRC`，防止下次同步再次引入变更。旧网关会重新把数据库中状态为 `UNKNOWN` 的 STOP 加入阻塞集合，包括已标记为 `STOP_SESSION_ENDED` 的记录。回滚后请重新核实现场情况。
