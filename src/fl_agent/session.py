"""A short original performance for checking dynamics, repeated notes and instrument timing."""

from typing import Literal


def compose_session(arrangement: Literal["piano", "band"] = "piano") -> dict:
    """Return eight bars of editable 84 BPM notes. Piano uses Keys. Band adds bass, guitar and sampled drums."""
    if arrangement not in ("piano", "band"):
        raise ValueError("Choose piano or band")
    solo = arrangement == "piano"
    tracks = {"Keys": []}
    if not solo:
        tracks.update({k: [] for k in ("Bass", "Guitar", "Kick", "Snare", "Hat", "Open")})
    ppq = 480

    def note(role, at, pitch, beats, velocity):
        tracks[role].append(dict(start=round(at * ppq), pitch=pitch, duration=round(beats * ppq),
                                 velocity=round(velocity / 127, 5)))

    # Sustain the inner voices while the top line answers, with slight left-to-right rolls.
    # Beat, length, bass, voicing with extensions. The second pass turns through A minor.
    chords = [
        (0, 2.83, 29, [52, 57, 60, 67]), (3.05, .64, 36, [52, 55, 60]),
        (4, 1.73, 28, [50, 55, 59, 66]), (6, 1.66, 33, [49, 55, 58, 64]),
        (8, 1.74, 26, [48, 53, 57, 64]), (10, 1.75, 31, [47, 53, 57, 64]),
        (12, 2.8, 36, [52, 59, 62, 67]), (15.05, .66, 35, [50, 55, 59, 64]),
        (16, 3.43, 29, [52, 57, 60, 67]), (20, 1.6, 28, [50, 56, 59, 65]),
        (21.82, 1.85, 28, [50, 56, 59, 67]), (24, 1.69, 33, [48, 55, 59, 64]),
        (26, 1.72, 38, [48, 54, 57, 64]), (28, .86, 26, [48, 53, 57, 64]),
        (29, .92, 31, [47, 53, 57, 64]), (30, 1.98, 36, [52, 57, 62, 67]),
    ]
    for ix, (at, length, root, pitches) in enumerate(chords):
        if solo:
            note("Keys", at, root + (12 if root < 33 else 0), length - .04, 65 if length > 1 else 48)
        for i, pitch in enumerate(pitches):
            note("Keys", at + .022 + (i * .013 if ix % 3 else (len(pitches) - i) * .012),
                 pitch, length - .077, [57, 54, 61, 68][i] + (ix * 7 % 9) - (12 if length < 1 else 0))

    # The guitar takes the answering phrases. Leave the first beat of each idea to the keys.
    for at, pitch, length, velocity in [
        (.57, 72, .71, 83), (1.52, 76, .24, 66), (1.83, 74, .68, 75), (2.6, 72, .38, 59),
        (3.51, 69, .29, 65), (4.17, 71, 1.05, 77), (5.34, 72, .15, 56), (5.57, 71, .24, 65),
        (6.24, 70, .91, 76), (7.25, 67, .25, 64), (7.59, 64, .32, 55),
        (8.09, 69, 1.22, 82), (9.56, 72, .32, 63), (10.05, 76, .81, 97),
        (11.08, 74, .26, 68), (11.44, 71, .21, 70), (11.75, 69, .18, 54),
        (12.53, 67, 1.27, 76), (14.06, 64, .48, 53), (14.75, 67, .48, 60),
        (16.58, 72, .35, 78), (17.09, 76, .39, 69), (17.57, 79, .52, 91),
        (18.27, 76, .21, 61), (18.58, 74, .34, 70), (19.09, 72, .39, 58),
        (19.78, 69, .19, 51), (20.13, 71, .84, 78), (21.56, 68, .6, 69),
        (22.5, 67, .46, 64), (23.14, 65, .35, 58), (23.63, 64, .27, 59),
        (24.15, 72, .64, 85), (25.05, 71, .41, 68), (25.58, 69, .37, 72),
        (26.07, 66, .83, 77), (27.22, 64, .26, 57), (27.56, 62, .31, 61),
        (28.22, 65, .53, 69), (29.1, 64, .26, 54), (29.52, 62, .33, 62),
        (30.15, 60, 1.42, 66), (30.8, 67, .84, 54), (31.13, 72, .79, 48),
    ]:
        role = "Keys" if solo or at < 4 or 8 <= at < 10 or 16 <= at < 18 or at >= 28 else "Guitar"
        # Avoid doubled note-offs when the melody shares a note with a held chord.
        if role == "Keys" and any(n["pitch"] == pitch and n["start"] < (at + length) * ppq
                                  and n["start"] + n["duration"] > at * ppq for n in tracks["Keys"]):
            continue
        note(role, at, pitch, length, velocity)

    if not solo:
        for at, pitch, duration, velocity in [
            (0, 29, 1.43, 83), (1.57, 36, .28, 61), (2.04, 41, .65, 68), (3.48, 35, .3, 59),
            (4, 28, 1.45, 76), (5.61, 35, .24, 58), (6, 33, 1.24, 83), (7.6, 37, .27, 58),
            (8, 38, 1.11, 80), (9.55, 33, .27, 56), (10, 31, 1.02, 75), (11.56, 35, .31, 66),
            (12, 36, 1.54, 82), (13.73, 31, .31, 60), (14.59, 36, .32, 64), (15.07, 35, .57, 66),
            (16, 29, 1.42, 80), (17.55, 36, .27, 62), (18.06, 41, .56, 80), (19.59, 31, .29, 59),
            (20, 28, 1.31, 77), (21.5, 35, .34, 67), (22.02, 40, .66, 70), (23.57, 32, .29, 65),
            (24, 33, 1.16, 84), (25.45, 36, .25, 57), (26, 38, 1.31, 78), (27.55, 33, .26, 65),
            (28, 38, .82, 76), (29, 31, .82, 72), (30, 36, 1.91, 76),
        ]:
            note("Bass", at + .009, pitch, duration, velocity)
        for bar in range(8):
            at = bar * 4
            for pos, vel in [(0, 104), (1.57, 82), (2.05, 94)]:
                if bar != 7 or pos != 1.57:
                    note("Kick", at + pos, 60, .22, vel - (bar * 5) % 9)
            if bar in (1, 3, 5):
                note("Kick", at + 2.8, 60, .14, 67)
            for pos in ([1.035] if bar == 7 else [1.035, 3.046]):
                note("Snare", at + pos, 60, .23, 91 if pos < 2 else 99)
            if bar in (2, 5):
                note("Snare", at + 2.72, 60, .13, 34)
            for i, velocity in enumerate([59, 41, 55, 46, 68, 42, 53, 47]):
                if bar == 7 and i > 4:
                    break
                hat = "Open" if i == 7 and bar in (1, 3, 6) else "Hat"
                note(hat, at + i / 2 + (.048 if i % 2 else .006) + .003 * ((i + bar) % 3),
                     60, .1, velocity + ((bar * 5 + i) % 7))
    for notes in tracks.values():
        notes.sort(key=lambda n: n["start"])
    return {"source": "composed_plan", "tracks": tracks, "bpm": 84, "ppq": ppq, "bars": 8}
