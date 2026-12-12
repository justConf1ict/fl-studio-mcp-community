# FL Studio 操作指南

客户端通过 `tools/list` 发现已注册的工具及其 JSON Schema。

## 混音台

以整理人声总线为例，先读取当前工程，再决定是否修改。所有示例编号都需要换成工程里的真实编号。主输出是 `0`，第一条 Insert 是 `1`，通道和效果槽从 `0` 开始。

1. 运行 `diagnose_connection` 和 `get_project_state(cached=false)`。保存当前 `project_token`。切换工程或重新加载脚本后要重新读。
2. 运行 `capture_mixer_snapshot`。省略 `tracks` 扫描全台，也可指定 `[0, 4, 5, 12]`。快照含推子位置及宿主报告的 dB、声像、立体声分离、静音、独听、录音准备、通道分配、已占用效果槽、湿度及所有外发路由。`review` 标出并行直达主输出、仅有侧链、旁通等情况。这些也可能是有意的编排。
3. 手动播放目标段落，再运行 `observe_mixer_levels(tracks=[0,4,5,12], seconds=5, hz=10)`。`no_playback` 表示观察期间没有播放，`no_signal_observed` 表示播放时未测到信号。采样可能漏掉瞬态，无法判定真峰值或是否削波。
4. 用 `preview_mixer_edits` 读取目标当前值并取得 `plan_id`。例如将第 4 轨改名，降低第一个已占用效果槽的混合量，并把第 5 轨作为第 12 轨的侧链输入。

```json
{
  "expected_project": "REPLACE_WITH_PROJECT_TOKEN",
  "changes": [
    { "track": 4, "control": "name", "value": "Lead Vocal" },
    { "track": 4, "control": "slot_mix", "slot": 0, "value": 0.25 },
    { "track": 5, "control": "send", "destination": 12, "value": 0 }
  ]
}
```

5. 向 `apply_mixer_edits` 传入 `plan_id` 和 `expected_project`。默认 `dry_run=true` 复核目标。认可改动后明确传 `dry_run=false`。控制器先检查目标身份、原值、重复写入和路由回路，再断开旧路由、执行其余改动并读回结果。
6. 结果为 `verified` 时保存 `undo_plan_id`。用它作为 `plan_id` 再次调用同一个工具可预览并撤回本次改动。之后手动修改过的目标会使原计划失效。再抓相同范围的快照，调用 `compare_mixer_snapshots(before_id, after_id)` 离线核对。

| 控件 | 目标和单位 |
| --- | --- |
| `volume` | `track`，0–1 的推子位置。0.8 不等于 −0.8 dB。 |
| `pan`、`stereo` | `track`，−1 至 1。 |
| `mute`、`effects` | `track`，布尔值。`effects` 控制整条轨的效果槽开关。 |
| `name`、`color` | `track`，名称或 FL 原生颜色整数。 |
| `slot_mix` | `track`、`slot` 0–9 和混合量 0–1。空槽会被拒绝。 |
| `send` | `track`、`destination`。`null` 断开，`0` 保留侧链，正数为归一化发送量。 |
| `channel` | `channel` 是全局 Channel Rack 编号，`value` 是混音轨编号。 |

每批 1–32 个已有目标。快照按页读取，快速变化的自动化并不冻结。固定硬件输出、插件内部路由和侧链触发仍需在 FL 检查。失败时程序尝试恢复已写入的值，并返回 `rollback_verified` 和 `unresolved`。回执丢失时保留 `runs/mixer`，先检查实时值。计划只允许实际投递一次。[连接与恢复](docs/controller-api.md)

## 音源与分轨

钢琴新版按音高校正了左右麦克风的时间差。更新前若已有旧版，请先把 `instruments/upright` 重命名保留，再执行 `fetch-piano`。`render.json` 的 `stereo.mono_fold_loss_db` 可以帮助发现手机外放时变薄的音色。[指标说明](docs/audio.md#measurements-and-limits)

`list_instruments` 只列出角色和文件可用性。`compose_session` 返回 `piano` 或 `band` 乐谱，把其中的 `tracks`、`bpm`、`ppq` 原样传给 `render_instrument_score`，另给一个新 `folder`。支持 1–12 个角色，每轨最多 256 个音符，VST3 每轨最多 128 个。音符结束时间上限 30 秒，另留 1 秒尾音。长混响需另用 DAW 渲染。

默认钢琴通过 `fetch-piano` 安装。使用自己的音色时，把[示例](examples/sound-kit.example.json)复制到项目根目录，填入已有文件的路径，再设置环境变量。

```powershell
Copy-Item .\examples\sound-kit.example.json .\sound-kit.json
# Edit sound-kit.json before running the next commands.
$env:FL_AGENT_SOUND_KIT = (Resolve-Path .\sound-kit.json).Path
.\.venv\Scripts\fl-agent.exe session runs/BandTake --arrangement band
```

音源配置文件相对路径从配置文件目录解析。MCP 客户端须在服务环境中设置同一个变量并重启服务。每个角色从三种方式选一种。

- `bank` 指向分区 JSON 数组。每项含 `file`、`root`（MIDI 音高）、`velocity`（1–127）和可选的 `sha256`。在最接近的根音里选最接近的力度，同区多条录音轮换。音高偏移上限一个八度。
- `samples` 提供 1–32 条原音高鼓采样，按顺序轮换。录音可用单声道或立体声 WAV/FLAC，8–192 kHz，每条最多 15 秒。
- `plugin` 指向已安装的可信 x64 VST3。可选 `preset` 指向工作区内的 `.vstpreset`。`transpose` 以半音为单位，先移调再检查 `key_range`，导出的 MIDI 与实际发给插件的音高一致。用 [VST3 探测](docs/vst-probe.md)单独验证低音区和预设。进程隔离用于避免插件崩溃拖垮主服务，无法为不可信插件提供安全沙箱。

`peak_db` 设定每轨归一化前的目标峰值，`pan` 范围 −1 至 1。总线样本峰值超出 −2 dBFS 时所有分轨等量衰减。`quiet_event_indices` 只提示起音窗口很弱的音符，余音或慢起音都可能影响检测。

自定义乐谱使用 `fl-agent session runs/Custom --score notes.json`。`start` 与 `duration` 的单位是 tick，力度范围 0–1。

```json
{
  "bpm": 84,
  "ppq": 96,
  "tracks": {
    "Keys": [
      { "start": 0, "duration": 144, "pitch": 60, "velocity": 0.51 },
      { "start": 48, "duration": 96, "pitch": 67, "velocity": 0.75 }
    ]
  }
}
```

## House 工程

`.\.venv\Scripts\python.exe scripts/run_workflow.py FirstHouse --kind short` 生成模板工程并验证保存的乐谱和自动化。加 `--sound-kit` 会从已保存的 Pattern 和 Playlist 读取音符，用 `Kick`、`Clap`、`Hi-hat`、`Bass`、`Chord`、`Lead` 六个本地角色渲染到单独目录。可再加 `--effect neo_fusion_master_glue` 试听效果。`--guide` 只用于核对节奏，会使用简化的合成引导音。离线试听不会把 VST3 状态写入 FLP。

### 在本机分析参考曲

试听原曲以核对 `analyze_reference_track` 给出的节拍、鼓击和分轨电平。模型分轨可能串音，`other` 合并了多个声部。

用已有 torch 和 torchaudio 的基础 Python 运行 `python -B -s scripts/setup_demucs.py`。脚本会检查版本和依赖并建立 `.venv-demucs`。若已有兼容环境，用 `FL_AGENT_DEMUCS_PYTHON` 指定其解释器。[安装脚本](scripts/setup_demucs.py)

若权重不在默认 UVR5 模型库，将 `FL_AGENT_DEMUCS_REPO` 设为包含 `955717e8-8726e21a.th` 的目录。修改配置后重启客户端中的服务进程。

### 实时写入恢复

实时写入的回执丢失时，先读取宿主状态，再决定是否重试。发现遗留锁时，核对进程、日志和目标工程，确认没有活动写入后再释放对应的锁。离线编辑可从原 FLP 或已校验的备份恢复。[实时控制器](docs/controller-api.md)

### 试听与核对

观察混音器前先播放目标段落。FL 的 MIDI API 未说明采样点在推子之前还是之后。需要判断实际增益变化时，测量导出的音频。[Image-Line MIDI API](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/midi_scripting.htm)

在 FL 中打开混音副本，试听音色和自动化，并在目标插件中观察侧链触发与增益衰减。[乐谱与自动化](docs/composition.md) · [音频导出](docs/audio.md)

按插件界面显示的物理单位选择参数值。[捕获音色](docs/presets.md) · [可访问的插件界面](docs/gui.md) · [独立 VST3 试听](docs/vst-probe.md)
