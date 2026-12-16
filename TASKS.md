# HYBRID 语音任务表

来源为 `HYBRID_Voice_Commands+(1).xlsm` 的 `Voice Commands` 工作表。下表保留原表的任务顺序、口令、例句和注释。

**Index 是新版清单编号。** 本机内窥镜的[任务协调器](src/utilities/runtime/tasks.py)和[语音映射](src/llm/mapping.py)仍使用运行时 ID 0–16。新版 Index 1（reset）对应当前 ID 12，Index 2–12 对应当前 ID 1–11。WebUI 按新版 Index 显示，Scrub Nurse 区的 1、17、18 通过 MQTT 控制远端。集成模式下，WebUI 和语音共用远端任务入口。说「reset」或「reset endoscope」只复位内窥镜（本机 ID 12）。说「reset scrub nurse」只请求远端复位（Index 1）。远端不可用时不会改为本机复位。语音触发（含 Stop）仍需开启 [LISTEN](src/llm/README.md)。

**[独立语音模式](src/llm/README.md#voice-only)** 通过 MQTT 发送 Index 0（stop）、1（reset scrub nurse）、17（grab 指定器械）和 18（give 指定器械）。17 只抓取。WebUI 和集成语音的 18 先核对持械，已持有同一器械时跳过抓取，空手时先抓取，持有其他器械时拒绝。独立语音的 18 先请求抓取。两种模式都需要本次匹配的成功回执，再携带 `params.expectedTarget` 请求递送。缺少器械名或器械不受支持时，17 和 18 都不会下发。下表保留原始示例，实际使用时需指定受支持的器械，例如「grab forceps」或「give me mayo scissors」。普通 scissors 不在网关支持列表中。

**集成模式下 Task 0 的执行范围**包含本机停止和在线时的远端停止请求。WebUI 的 INTERRUPT、快捷键 `I` 和已受理的语音 Stop 共用这条路径。远端回执独立显示。原版网关忙时会返回 `BUSY`，原版控制器不支持 `stop`。新版控制器确认停稳后会松开夹爪，器械可能掉落。本机停止成功不能证明远端已停稳或已松爪。详见 [MQTT 行为](src/utilities/mqtt_broker/README.md#stop)。

| Index | Task | Voice Command | 粵語例句 | 粵英混合例句 | 中文注释 |
| ---: | --- | --- | --- | --- | --- |
| 0 | stop | stop, 停, halt, freeze, stop it, emergency stop, stop all tasks | 停！<br>即刻停晒所有嘢！ | Stop！<br>Stop，停晒所有 task！ | 直接急停。听到“stop”或“停”的声音立即停止一切任务。 |
| 1 | reset | reset, reset endoscope, reset scrub nurse, neutral, home, reset position, go home, recenter | 支內窺鏡返原位<br>遞器械嗰部機返原位 | 幫我 reset 支 scope<br>幫我 reset 部 scrub nurse | 默认将内窥镜复位。指定目标时，仅让对应机器回到初始位置。 |
| 2 | go forward | go in, go inside, go forward, move forward, move in, advance, go deeper, forward | 再入啲<br>支鏡推入去少少 | Push 入去少少<br>Advance 支 Scope | 将内窥镜向前Linear送入，使镜头深入。 |
| 3 | go backward | pull back, pull out, move back, move backward, back out, withdraw, retreat, reverse, backward | 褪後少少<br>支鏡拉返出少少 | 支 scope 褪後啲<br>Pull 支 scope 出少少 | 将内窥镜向后Linear拉出，使镜头退回。 |
| 4 | zoom in | zoom in, magnify the view, enlarge the image, increase magnification | 放大個畫面<br>個畫面放大啲 | Zoom in 少少<br>幫我 zoom in 個畫面 | 调整摄像头缩放倍率，放大视角中的画面。 |
| 5 | zoom out | zoom out, reduce magnification, shrink the image, decrease magnification | 縮細個畫面<br>個畫面縮細啲 | Zoom out 少少<br>幫我 zoom out 個畫面 | 调整摄像头缩放倍率，缩小视角中的画面。 |
| 6 | look up | tip look up, tip look top, tip tilt up, bending up, bending top, bend up, look up, | 向上望少少<br>鏡頭望高啲 | 個 tip 向上 bend 少少<br>個 tip bend 高啲 | 向上弯曲内窥镜头部，使镜头向上看，不旋转镜头。 |
| 7 | look down | tip look down, tip look bottom, bending down, bending bottom, bend down, look down, | 向下望少少<br>鏡頭望低啲 | 個 tip 向下 bend 少少<br>個 tip bend 低啲 | 向下弯曲内窥镜头部，使镜头向下看，不旋转镜头。 |
| 8 | look left | tip look left, tip pan left, bending left, bend left, look left, scope look left, turn left | 向左望少少<br>望左邊啲 | 個 tip 向左 bend 少少<br>個 tip bend 去左邊少少 | 向左弯曲内窥镜头部，使镜头向左看，不旋转镜头。 |
| 9 | look right | tip look right, tip pan right, bend right, look right, scope look right, turn right | 向右望少少<br>望右邊啲 | 個 tip 向右 bend 少少<br>個 tip bend 去右邊少少 | 向右弯曲内窥镜头部，使镜头向右看，不旋转镜头。 |
| 10 | rotate left | rotate left, rotate counterclockwise, rotate anticlockwise, spin left, roll left, twist left,  self-rotate left | 個鏡頭向左扭少少<br>個鏡頭逆時針轉少少 | 個鏡頭向左 rotate 少少<br>Rotate 個鏡頭，逆時針 | 单独向左逆时针旋转镜头，从镜头视角进行旋转。 |
| 11 | rotate right | rotate right, rotate clockwise, spin right, roll right, twist right,  self-rotate right | 個鏡頭向右扭少少<br>個鏡頭順時針轉少少 | 個鏡頭向右 rotate 少少<br>Rotate 個鏡頭，順時針 | 单独向右顺时针旋转镜头，从镜头视角进行旋转。 |
| 12 | bird eye view | bird's eye view, bird eye view, birds eye view, bird, birds, bird view | 轉去俯視嗰個角度 | 轉去 bird’s-eye view<br>畀個 bird’s-eye view 我睇吓 | 切换到能够看到全局的鸟瞰视角。规定只有bird和鸟瞰会触发，向下看的自然语言不包括 |
| 13 | clean lens | lens cleaning, clean the lens, clean lens, clean it, lens cleaner, wipe the lens, wipe lens, clean the camera, clean camera, lens clean | 清潔個鏡頭<br>幫我洗乾淨個鏡頭 | Clean 個 lens<br>幫我 clean 個鏡頭 | 联合启用喷水（spray water）和喷雾（spray air），清理镜头上的血污。 |
| 14 | spray water | spray water, water spray, spray water on the lens | 噴水<br>幫我噴啲水沖個鏡頭 | Spray water<br>幫我 spray water 沖個 lens | 单独喷水，冲洗镜头上的血污。 |
| 15 | spray air | spray air, air spray, spray air on the lens | 噴霧<br>幫我開噴霧 | Spray air<br>幫我開 spray air | 单独启用喷雾（spray air）功能。 |
| 16 | tracking | tracking [object], track [object], follow [object], | 跟住嗰把鉗<br>用鏡頭跟實嗰把鉗 | 幫我 track 住嗰支 grasper<br>Follow 住嗰支 grasper | 自动追踪指定物件，例如 tracking the grasper 表示镜头自动追踪抓钳。 |
| 17 | grab | grasp [instrument], pick up [instrument] | 拎起把剪刀<br>夾起嗰把鉗 | Grasp 嗰把剪刀<br>Pick up 嗰支 grasper | 让机械臂抓取指定的手术器械。 |
| 18 | give | give me [instrument], hand me [instrument], pass me [instrument] | 畀把剪刀我<br>遞把鉗畀我 | 畀把 scissors 我<br>遞支 grasper 畀我 | 递送指定器械。WebUI 和集成语音可在 Grab 后使用 Give，也可直接使用 Give。 |
