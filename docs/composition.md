# 编曲、Piano Roll 与原生自动化

## 时间和音符

需要单独编辑共享 Pattern 的一段时，先在 FL 中建立独立 Pattern。含变速或变拍的工程须分段换算。

## Piano Roll 双向桥

1. 用 `.\scripts\Install.ps1` 安装 **Agent Score**。移动 mailbox 时，将其绝对路径以 UTF-8 写入脚本旁的 `piano-mailbox.txt`，或在启动 FL 前设置 `FL_AGENT_PIANO_DIR`。
2. 在目标的 Piano Roll 中运行 Agent Score，核对工程、Pattern、通道和 PPQ 后确认请求。应用修改时，在同一目标再次运行脚本。
3. 需要确认持久化时，保存并重新打开副本，再次读取乐谱。若应用状态不确定，先重新读取实际乐谱，再决定是否重试。

当前 Piano Roll API 只提供活动 score 与节拍数据。工程、Pattern 与通道身份由操作者在确认框中核对。宿主的实际文件访问、确认框和脚本执行需要在交互式 FL 中实测。[Image-Line Piano Roll 脚本参考](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/pianoroll_scripting_api.htm)

## 真实 Automation Clip

从宿主确认目标参数及其物理单位。创建扫频时，选择普通速度且未启用 LFO 的原型。

若目标还未绑定，在工程副本中圈选小节，对控件使用 **Create automation clip**。第三方参数也可从 **Current project** 中选取。可用 **Turn into automation clip** 将 Pattern Event Automation 转换为剪辑。[Image-Line Automation Clips](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/playlist_automationclip.htm)

在 FL 打开并渲染副本，核对目标名称、实际响应和听感。[PyFLP AutomationEvent](https://pyflp.readthedocs.io/en/latest/_modules/pyflp/channel.html) · [DawVert 控制器和点类型](https://github.com/SatyrDiamond/DawVert/blob/main/objects/file_proj/_flp/auto.py)

## Playlist 副本编辑

需要裁剪音频或执行时间拉伸时，在 FL 中编辑副本。
