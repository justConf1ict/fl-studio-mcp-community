# Audio analysis and export

## Master and stems in FL Studio

1. Save your song copy in Song mode with the intended Playlist selection and channel routing. Clear the selection for a whole-song render. Make sure FL can resolve factory macros, absolute paths and plugin-private libraries.
2. Set the render tail, bit depth, insert effects and master effects in FL's export dialog. Set the time range there and enable **Split mixer tracks** for mixer stems. Playlist stems use a different export mode. [Image-Line export manual](https://www.image-line.com/fl-studio-learning-content/fl-studio-online-manual/html/fformats_save_export.htm)
3. Check the split-track filenames FL uses on your installation, including any prefix.
4. Audition the render against the arrangement. Plugin dialogs, unavailable assets and host activity can affect the result.

If the CLI returns without a decodable output, export the project copy from FL’s interactive export dialog and pass that WAV to the analysis tools.

## Reproduce the host checks

Run from the repository root in the same interactive Windows session as FL. Set the paths to your FL installation and an audible project copy.

```powershell
$env:FL_STUDIO_EXE = 'C:\Program Files\Image-Line\FL Studio 2026\FL64.exe'
$env:FL_RENDER_TEST_PROJECT = (Resolve-Path '.\runs\SongCopy\MySong.flp').Path
.venv\Scripts\python -m pytest tests/test_audio_host.py -k real_host_render -s
```

For the split-track check, set `FL_RENDER_TEST_STEMS` to a JSON array containing the exact split WAV filenames and run the same command with `-k real_host_stems`. Enable split mode in the FL exporter before this check.

## Measurements and limits

- `stereo.mono_fold_loss_db` compares the power of a mono downmix, `(L + R) / 2`, with the mean power of the stereo channels. Identical channels lose 0 dB. A one-sided signal loses about 3 dB. Exact cancellation sets `mono_cancelled` and leaves the loss null. Silence and mono inputs have no measurable stereo loss. Check important notes individually because the full mix can hide a weak melody.
- Use true peak as an estimate. Compliance metering requires a calibrated meter. [ITU-R BS.1770](https://www.itu.int/rec/R-REC-BS.1770-5-202311-I)
- Tempo and transient estimates may miss legato, half-time or syncopated material. Pitch estimates work best on isolated periodic material.
- For overlap analysis, choose time-aligned stems rendered at their actual mix levels. Audition flagged regions. Timbre, transients and stereo placement can change perceived masking.
- For reference comparison, select corresponding musical regions and match loudness before auditioning.
