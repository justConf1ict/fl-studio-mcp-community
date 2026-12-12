# MIDI controller and live operations

Run `.\scripts\Install.ps1` to install the controller. Create **FL Agent Commands** and **FL Agent Replies** in loopMIDI. In FL MIDI Settings select **FL Studio Agent** on the Commands input, enable the Replies output, and assign both the same FL port number. Keep the reverse directions disabled. Configure alternative unique port names with `FL_AGENT_MIDI_OUT` for Commands and `FL_AGENT_MIDI_IN` for Replies. [Image-Line MIDI scripting manual](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/midi_scripting.htm)

Use one server process per physical MIDI port pair. Run `.\scripts\Diagnose.ps1` before connecting your MCP client, or call `diagnose_connection` from the connected client. A ready controller reports `live: true`. For [mixer snapshots, routing and guarded batches](../TOOLS.md#混音台), check `mixer_ready: true` too. This second check tests the running controller, even when a newer file is already on disk.

If a port is missing or ambiguous, check both virtual port names and directions. If a script differs, check the actual FL user data directory, install to it using `-UserData` and reload the controller in FL. Set `FL_AGENT_USER_DATA` for the MCP server if you use a non-default directory. The three files under `Settings/Hardware/FLAgent` must travel together. [Recovery after a lost response](../TOOLS.md#实时写入恢复)

Use an interactive FL session to verify callback delivery, plugin response and playback timing. For score readback use the [Piano Roll bridge](composition.md#piano-roll-双向桥).
