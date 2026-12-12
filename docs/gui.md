# Windows UI Automation and plugin discovery

Configure `FL_AGENT_PLUGIN_DB` when FL's plugin database lives outside Documents. Use the [preset capture workflow](presets.md) to verify that a specific sound library and patch load. [Image-Line Browser manual](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/browser.htm)

## Controlling a visible plugin

Open the copy returned by `prepare_gui_copy` and bring its plugin editor to the foreground. Read back the plugin preset or render audio to verify which sound patch loaded.

If UI Automation cannot identify a unique control in a custom-drawn editor, use the plugin's own browser or a saved preset. If a control vanishes during a write, verify its current state before retrying.
