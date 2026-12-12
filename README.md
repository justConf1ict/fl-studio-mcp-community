# FL Studio MCP · EffectorIsCode

用一句话让 AI 读混音台、整理路由、试听效果，或把一段乐谱录成可编辑的 MIDI 和分轨 WAV。服务在 Windows 本机运行，通过标准输入输出连接支持 MCP 的客户端。附 25 个效果预设与可自行编译的 VST3 源码。

[下载源码 ZIP](https://github.com/justConf1ict/fl-studio-mcp-community/archive/refs/heads/main.zip) · [混音台操作](TOOLS.md#混音台) · [效果器](docs/effector-is-code.md) · [AI SYNTH](https://github.com/justConf1ict/ai-synth-community) · [English](#english)

## 第一次使用，先听钢琴

准备 Windows x64、PowerShell 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。安装脚本使用 Python 3.11–3.13。下载 ZIP 并解压，或运行 `git clone https://github.com/justConf1ict/fl-studio-mcp-community.git`。在能看到 `scripts` 目录的项目根目录打开 PowerShell。

```powershell
.\scripts\Install.ps1 -OfflineOnly -WithVstProbe
.\scripts\Diagnose.ps1 -OfflineOnly
.\.venv\Scripts\fl-agent.exe fetch-piano
.\.venv\Scripts\fl-agent.exe session runs/FirstTake
```

打开 [`runs/FirstTake`](#输出文件) 中的 `mix.wav` 即可试听。第一段约 24 秒，使用 47 条真实立式钢琴录音，有轻、中、重三档力度和同音轮换。此路径无需 FL Studio、模型密钥或商业音源。安装依赖及第一次下载钢琴时需要网络。`-OfflineOnly` 会跳过 FL 控制器安装。

诊断应显示 `"ok": true`。它检查 MCP 握手、工具、乐谱和预设。`effector_vst3` 在自行编译前可以为空。钢琴下载约 10 MB，仅提取固定版本中通过 SHA-256 校验的音源。下载受限时，可手动保存[同一版本 ZIP](https://codeload.github.com/justConf1ict/ai-synth-community/zip/2926f9acebc046b09c524a915c5326aa68758a4d)，再运行 `.\.venv\Scripts\fl-agent.exe fetch-piano --archive C:\Music\piano.zip`。

### 输出文件

| 文件 | 用法 |
| --- | --- |
| `mix.wav` 和 `01-Keys.wav` 等 | 44.1 kHz 立体声浮点音频。把所有分轨从相同起点按原增益相加即可重建混音。 |
| `performance.mid` | 把音符、力度、速度和各声部导入 DAW。MIDI 本身不携带音色。 |
| `render.json` | 音源类型、移调、疑似静音片段、响度和峰值。 |

每次选择新目录，已有作品不会被覆盖。想使用自己的 VST3、鼓采样或七轨编曲，请看[音源配置](TOOLS.md#音源与分轨)。

## 连接 AI 和 FL Studio

先在同一目录按需运行其中一条命令。它会打印带本机绝对路径的配置，不会修改任何客户端文件。

```powershell
.\.venv\Scripts\fl-agent.exe config codex
.\.venv\Scripts\fl-agent.exe config claude
```

1. 把结果合并到客户端已有的配置，保留其他服务。重启对应 MCP 服务后即可使用音频分析、乐谱、离线乐器和文件工具。[Codex 示例](examples/codex-mcp.toml) · [Claude 示例](examples/claude-mcp.json)
2. 实时控制需要支持 MIDI 脚本 API 38 及以上的 FL Studio。保存工程副本，运行 `.\scripts\Install.ps1 -WithVstProbe`。安装器把脚本写到 FL 用户数据目录，更新前备份内容不同的旧文件。自定义数据路径可传 `-UserData`。
3. 建立两个独立虚拟 MIDI 端口。在 FL 的 MIDI 设置中启用 **FL Agent Commands** 输入并指定 **FL Studio Agent**，启用 **FL Agent Replies** 输出。两者选同一端口号，关闭反向连接。详见[连接与排查](docs/controller-api.md)。
4. 运行 `.\scripts\Diagnose.ps1`，或从已连接的客户端调用 `diagnose_connection`。`"live": true` 表示控制器就绪，`"mixer_ready": true` 表示当前加载的脚本支持混音台快照与批量修改。每对端口只接一个服务进程。

可以直接对 AI 说

> 先只读检查当前工程。列出鼓、贝斯、人声和主输出的路由、效果槽、旁通与侧链。标出可能重复送到主输出的轨道，先给我看修改计划。

> 用我工作区里的 vocal.wav 试听 neo_soul_vocal_strip，截取前 10 秒。输出处理版和等响度 A/B，不动当前工程。

实时混音修改分为快照、预览、复核、执行和撤回。执行前核对工程与目标值。超时后先读回状态，避免重复写入。[操作示例与限制](TOOLS.md) · [效果器编译和试听](docs/effector-is-code.md)

## 适用范围

- 乐谱渲染在独立进程或本机采样引擎中进行，和 FL 工程导出是两条路径。真实导出需要安装 FL 并准备可正常播放的工程。[音频分析与导出](docs/audio.md)
- `fl-agent generate MySong --kind short` 用本机受支持的 FL 2025/2026 原厂模板生成带引导声部的 House 工程。模板按文件指纹检查。原生 FLP 读取仅支持已识别的布局，包括部分 26.1.7.5654 工程。其他版本请先用副本验证。[编曲与 Piano Roll](docs/composition.md)
- 实时操作会影响当前 FL 会话。请先保存，并检查模型建议。插件可执行本机代码，只从可信来源加载。诊断、快照、录音和日志可能含私人信息，分享前请检查。

## English

A local Windows stdio MCP server for FL Studio. Start from the repository root with the four PowerShell commands above. They create a Python environment using [uv](https://docs.astral.sh/uv/), test the offline connection, verify a pinned CC0 upright piano and render editable MIDI plus stereo WAV to `runs/FirstTake`. Use a new folder for each take.

For live control, run `.\scripts\Install.ps1 -WithVstProbe`, [configure the two virtual MIDI ports](docs/controller-api.md) and check `.\scripts\Diagnose.ps1`. Use the absolute paths in the [Codex](examples/codex-mcp.toml) or [Claude](examples/claude-mcp.json) example. Capture a mixer snapshot first. Review planned edits before applying them to a project copy. The [optional plugin](docs/effector-is-code.md) includes a standalone, level-matched A/B workflow.

Print the configuration with `.\.venv\Scripts\fl-agent.exe config codex` or `config claude`. Merge the entry with your existing servers. When upgrading the piano from an earlier edition, rename the previous `instruments/upright` directory to keep it, then run `fetch-piano` again.

Run `.\.venv\Scripts\python.exe -m pytest -q` for tests. Host rendering, third-party instruments and native plugin tests require their corresponding local fixtures. See [host checks](docs/audio.md#reproduce-the-host-checks) and [VST3 checks](docs/vst-probe.md).

## 许可与来源 · Licensing

- 原创 MCP 代码、脚本和 `presets/effector_is_code` 下的预设使用 [MIT](LICENSE)。Original MCP code, scripts and preset files are MIT licensed.
- `effector_is_code/` 下的原创插件代码单独使用 [AGPL-3.0-only](effector_is_code/LICENSE)。The plugin has separate terms. JUCE, Cmajor and other dependencies retain their own licenses.
- 可选钢琴录音来自 [Versilian Studios VSCO 2 Community Edition](https://github.com/sgossner/VSCO-2-CE/tree/440300901dfe9275fd84e0b7763af1f8443ae62e/Keys/Upright%20Nr1)，遵循 [CC0](https://github.com/sgossner/VSCO-2-CE/blob/440300901dfe9275fd84e0b7763af1f8443ae62e/LICENSE)。[AI SYNTH 采样清单](https://github.com/justConf1ict/ai-synth-community/blob/2926f9acebc046b09c524a915c5326aa68758a4d/frontend/public/upright/bank.json)
- Independent project. FL Studio, factory templates, third-party plugins, commercial presets and personal sample libraries are not distributed here.
