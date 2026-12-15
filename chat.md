**MQTT is fixed. Streaming is still disconnected.**

I checked your running Windows system and the attached Ubuntu log.

| Component | Current status |
|---|---|
| MQTT authentication | ✅ Connected |
| Scrub Nurse heartbeat | ✅ Online |
| RealSense RGB | ✅ 1280×720 @ 30 FPS |
| RealSense depth | ✅ 640×480 @ 30 FPS |
| Ubuntu streaming observer | ✅ Running |
| Stream discovery | ✅ Successful |
| WebSocket connection | ❌ 0/5 connected |
| Camera calibration | ❌ Validation error |

### 1. Camera calibration — fixed in the repository

I reproduced the repeated Ubuntu warning:

```text
[scrub_stream_observer]: Invalid camera.calibration
```

The validator was rejecting NumPy numeric values from ROS. I've corrected [ros_observer.py](E:/Projects/CRF/src/utilities/scrub_stream/ros_observer.py). Update the Ubuntu checkout to receive this fix.

### 2. WebSocket connectivity — still unresolved

My Windows connectivity check to `192.168.31.216:8765` failed. The available evidence doesn't establish whether Ubuntu's firewall, Windows restrictions, or another network issue is responsible.

Please run these commands in your **second Ubuntu terminal**, without stopping ROS:

```bash
ss -ltnp | grep 8765
sudo ufw status
```

And in a separate **Windows PowerShell** terminal:

```powershell
Test-NetConnection 192.168.31.216 -Port 8765
```

Send me those outputs.

### 3. Improved diagnostics

I've also updated Windows to display individual WebSocket connection errors in the dashboard and write them to the run log. These changes take effect after restarting the dashboard.

All 12 streaming tests and 5 dashboard tests passed. The live session remains untouched.