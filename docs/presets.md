# LABS and Serum instrument presets

## Select LABS Soft Piano

1. In a project copy, add LABS VST3, choose **Soft Piano** in its browser, and play a note. From the FL wrapper choose **Save preset as** and save `LABS-Soft-Piano.fst` in the MCP workspace. A generator's **Save channel state as** also produces an FST. [Image-Line FST reference](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/fformats_other_fst.htm)
2. Apply the captured FST to a generated project copy, reopen the result in FL, check the patch name, and audition a short passage.

Omit `--apply` to preview.

```powershell
.venv\Scripts\python -m fl_agent.presets MyGeneratedSong.flp LABS-Soft-Piano.fst MySoftPianoSong.flp --require-program --apply
```

## Serum and Serum 2

Use the same sequence with the appropriate plugin and patch. Load the chosen patch in Serum's browser and save the resulting FL wrapper state for repeatable recall.

The plugin must be installed, licensed where applicable, and able to find its sample library.
