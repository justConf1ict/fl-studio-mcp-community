"""Read one expressly supplied recording and measure a provisional electronic-music grid."""

import math
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import ndimage, signal

from .projects import workspace


BANDS = ("low", "mid", "high")
EDGES = (30, 180, 2200, 16000)
MAX_SECONDS = 900


def _input(path):
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ValueError("Provide one local audio file")
    text = str(path)
    if "://" in text or text.startswith(("\\\\", "//")):
        raise ValueError("Choose one local file rather than a URL or network share")
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = workspace() / candidate
    candidate = candidate.resolve(strict=True)
    if not candidate.is_file():
        raise ValueError("The reference must be a regular audio file")
    return candidate


def _features(file, frames):
    # Keep channel powers separate so a wide or opposite-polarity signal survives.
    rate = file.samplerate
    hop = max(1, round(rate * .005))
    fft_size = 2 ** math.ceil(math.log2(rate * .027))
    window = signal.windows.hann(fft_size, sym=False).astype("float32")
    frequency = np.fft.rfftfreq(fft_size, 1/rate)
    boundaries = np.searchsorted(frequency, np.minimum(EDGES, rate/2))
    boundaries[-1] = min(len(frequency), boundaries[-1] + 1)
    count = math.ceil(frames/hop)
    flux = np.zeros((count, 3), dtype=np.float32)
    power = np.zeros_like(flux)
    remaining, written = frames, 0
    buffer = np.zeros((fft_size//2, file.channels), dtype="float32")
    previous = np.zeros(len(frequency), dtype="float32")
    weight = 2.0 / (fft_size * np.sum(window**2))
    while written < count:
        n = min(64, count-written)
        needed = fft_size + (n-1)*hop - len(buffer)
        block = file.read(min(remaining, needed), dtype="float32", always_2d=True)
        if len(block) != min(remaining, needed):
            raise ValueError("Reference decoder returned fewer frames than promised")
        if not np.isfinite(block).all():
            raise ValueError("Decoded audio contains non-finite samples")
        remaining -= len(block)
        buffer = np.concatenate((buffer, block))
        if len(block) < needed:
            buffer = np.pad(buffer, ((0,needed-len(block)),(0,0)))
        windows = np.lib.stride_tricks.sliding_window_view(buffer, fft_size, axis=0)[::hop][:n]
        spectrum = np.fft.rfft(windows*window, axis=-1)
        density = np.mean(abs(spectrum)**2, axis=1) * weight
        compressed = np.log1p(120 * np.sqrt(density))
        rises = np.maximum(0, np.diff(compressed, axis=0, prepend=previous[None,:]))
        previous = compressed[-1]
        for i, (lo, hi) in enumerate(zip(boundaries, boundaries[1:])):
            if hi > lo:
                power[written:written+n,i] = density[:,lo:hi].sum(axis=1)
                flux[written:written+n,i] = rises[:,lo:hi].sum(axis=1)
        buffer = buffer[n*hop:].copy()
        written += n
    return flux, power, hop/rate


def _novelty(flux, dt):
    length = max(3, round(.22/dt) | 1)
    floor = ndimage.median_filter(flux, size=(length,1), mode="nearest")
    onset = np.maximum(0, flux - .65*floor)
    peaks, weights = [], []
    for b in range(3):
        column = onset[:,b]
        # The per-band floor prevents numerical FFT leakage from becoming an onset train.
        scale = float(np.quantile(column, .97))
        scale = max(scale, float(column.max())*.065, .001)
        envelope = np.minimum(4, column / scale)
        pos, _ = signal.find_peaks(envelope, distance=max(1, round(.044/dt)),
                                   height=.20, prominence=.115)
        peaks.append(pos)
        weights.append(envelope[pos])
        onset[:,b] = envelope
    return onset, peaks, weights


def _rhythm(onset, peaks, weights, dt, target):
    if sum(map(len, peaks)) < 10 or len(onset)*dt < 4:
        return [], None, 0.0
    # Summing separate autocorrelations avoids treating a clap paired with a kick
    # as equivalent to a repetition of the kick itself.
    correlations = []
    for col in onset.T:
        x = col-np.mean(col)
        energy = float(np.dot(x,x))
        if energy < 1e-5:
            correlations.append(np.zeros(len(col)))
            continue
        r = signal.correlate(x,x,mode="full",method="fft")[len(x)-1:]
        correlations.append(r/energy)
    ac = np.average(correlations, axis=0, weights=(.48,.23,.29))
    lags = np.arange(len(ac))
    values = np.arange(50.0, 210.01, .1)
    scores = np.zeros_like(values)
    for mult, weight in ((1,.38),(2,.22),(3,.10),(4,.16),(8,.09),(12,.05)):
        scores += weight * np.interp(mult*60/(values*dt), lags, ac, right=0)
    locs = list(signal.find_peaks(scores, distance=14)[0])
    locs += [0,len(values)-1]
    locs.sort(key=lambda i: scores[i], reverse=True)
    weighted_times = np.concatenate(peaks)*dt
    strength = np.concatenate([w*mult for w,mult in zip(weights,(.6,.22,.18))])
    if not strength.sum():
        return [],None,0.0
    best = []
    for idx in locs[:14]:
        trials = np.arange(max(50,values[idx]-.9),min(210,values[idx]+.9)+.015,.03)
        quality=[]
        for bpm in trials:
            angle=np.exp((2j*np.pi*bpm/60)*weighted_times)
            phase_strength=(.64*abs(np.dot(strength,angle))+.36*abs(np.dot(strength,angle**2)))/strength.sum()
            quality.append(.83*np.interp(bpm,values,scores)+.17*phase_strength)
        j=int(np.argmax(quality))
        best.append((float(trials[j]),float(quality[j])))
    best.sort(key=lambda pair:pair[1],reverse=True)
    high=best[0][1]
    if high < .13:
        return [(round(b,2),round(max(0,s),3)) for b,s in best[:5]],None,0.0
    # A tempo hint can resolve equally plausible metrical levels only when the
    # recording has periodic evidence near the hint.
    contenders=[v for v in best if v[1]>=max(.13,high*.75)]
    if target is None:
        chosen=best[0]
    else:
        nearby=[v for v in contenders if abs(math.log2(v[0]/target)) < .1]
        chosen=min(nearby,key=lambda v:abs(math.log2(v[0]/target))) if nearby else best[0]
    return [(round(b,2),round(max(0,s),3)) for b,s in best[:8]],chosen[0],min(1,max(0,chosen[1]))


def _phase(peaks, weights, dt, period, duration, start):
    hist=np.zeros(96)
    for pos,w,importance in zip(peaks,weights,(.62,.27,.11)):
        bins=np.rint((pos*dt%period)/period*96).astype(int)%96
        hist+=np.bincount(bins,weights=w*importance,minlength=96)
    profile=ndimage.gaussian_filter1d(hist,2.4,mode="wrap")
    phase=float(np.argmax(profile)*period/96)
    if phase>period*.95:
        phase-=period
    # A modulo-period phase near zero can be slightly negative. Keep beat zero
    # near the clip start and clip the published bar anchors to the analysis window.
    beat_times=np.arange(phase,duration,period)
    accent=np.zeros(len(beat_times))
    for pos,w,importance in zip(peaks,weights,(.8,.16,.04)):
        t=pos*dt
        beat=np.rint((t-phase)/period).astype(int)
        err=t-(phase+beat*period)
        valid=(beat>=0)&(beat<len(beat_times))&(abs(err)<.09*period)
        np.add.at(accent,beat[valid],importance*w[valid]*np.exp(-.5*(err[valid]/(.05*period))**2))
    accents=[float(np.mean(accent[i::4])) if len(accent)>i else 0 for i in range(4)]
    order=np.argsort(accents)[::-1]
    margin=(accents[order[0]]-accents[order[1]])/max(max(accents),1e-8)
    # The phase is an accent-based proposal. Four-on-the-floor music often does
    # not contain a unique audible downbeat in the kick envelope.
    winner=int(order[0]) if margin>.025 else 0
    first_bar=phase+winner*period
    bars=[round(float(start+t),4) for t in np.arange(first_bar,duration,4*period) if t>=0]
    grid={"assumed_beats_per_bar":4,"beat_period_seconds":round(period,6),
          "beat_phase_seconds":round(start+phase,4),"bar_anchor_seconds":round(start+first_bar,4),
          "bar_starts_seconds":bars,"downbeat_confidence":round(float(margin),3),
          "downbeat_verified":False,"accent_scores_by_phase":[round(v,4) for v in accents]}
    return phase,first_bar,grid


def _swing(times, weights, phase, period):
    step=period/4
    bins={}
    for t,w in zip(times,weights):
        i=round((t-phase)/step)
        residual=t-(phase+i*step)
        if abs(residual) <= .475*step and (i not in bins or w>bins[i][1]):
            bins[i]=(t,w)
    ratios=[]
    for i,(t,w) in bins.items():
        if i%2 and i-1 in bins:
            ratio=(t-bins[i-1][0])/(2*step)
            if .32<=ratio<=.735:ratios.append(ratio)
    count=len(ratios)
    if count<8:
        return {"pairs":count,"ratio_pct":None,"offset_ms":None,"confidence":0.0}
    val=float(np.median(ratios))
    iqr=float(np.subtract(*np.percentile(ratios,[75,25])))
    confidence=min(1,count/32)*max(0,1-iqr/.23)
    return {"pairs":count,"ratio_pct":round(100*val,2) if confidence>=.2 else None,
            "offset_ms":round((val-.5)*period*500,2) if confidence>=.2 else None,
            "iqr_pct_points":round(100*iqr,2),"confidence":round(confidence,3)}


def _summary(power,peaks,dt,window_start,window_end):
    a,b=max(0,int(window_start/dt)),min(len(power),math.ceil(window_end/dt))
    energy=power[a:b].mean(axis=0) if b>a else np.zeros(3)
    total=float(energy.sum())
    duration=window_end-window_start
    rows={}
    for col,key in enumerate(BANDS):
        events=int(np.sum((peaks[col]*dt>=window_start)&(peaks[col]*dt<window_end)))
        rows[key]={"onsets":events,"onsets_per_second":round(events/duration,3),
                   "power_share":round(float(energy[col])/total,4) if total>1e-12 else None}
    return {"band_power_db":round(10*math.log10(total),2) if total>1e-12 else None,"bands":rows}


def analyze_reference_track(path: str,start_seconds: float=0,end_seconds: float|None=None,
                            target_bpm: float|None=None) -> dict:
    """Analyze the supplied local recording in memory; all positions are file seconds."""
    if target_bpm is not None and (type(target_bpm) not in (float,int) or not 50<=target_bpm<=210):
        raise ValueError("target_bpm must be 50–210")
    source=_input(path)
    with sf.SoundFile(str(source)) as f:
        if f.channels not in (1,2) or not 8000<=f.samplerate<=192000 or not len(f):
            raise ValueError("Choose non-empty mono/stereo audio at 8–192 kHz")
        sr=f.samplerate
        duration=len(f)/sr
        end=duration if end_seconds is None else end_seconds
        if (type(start_seconds) not in (float,int) or type(end) not in (float,int)
                or not 0<=start_seconds<end<=duration+1e-8 or end-start_seconds>MAX_SECONDS):
            raise ValueError("Select a finite interval inside the file, no longer than 900 seconds")
        first,last=round(start_seconds*sr),min(len(f),round(end*sr))
        if first>=last:
            raise ValueError("Selected range contains no decoded samples")
        f.seek(first)
        flux,power,dt=_features(f,last-first)
        media={"name":source.name,"format":f.format,"subtype":f.subtype,"sample_rate":sr,
               "channels":f.channels,"duration_seconds":round(duration,5),
               "start_seconds":first/sr,"end_seconds":last/sr,"decoded_frames":last-first}
    start=first/sr
    span=(last-first)/sr
    onset,peaks,weights=_novelty(flux,dt)
    candidates,bpm,confidence=_rhythm(onset,peaks,weights,dt,target_bpm)
    tempo={"bpm":round(bpm,2) if bpm else None,"evidence_score":round(confidence,3),
           "candidates":[{"bpm":b,"score":s} for b,s in candidates],
           "half_bpm":round(bpm/2,2) if bpm else None,"double_bpm":round(bpm*2,2) if bpm else None,
           "target_hint_bpm":target_bpm}
    grid,groove=None,None
    sections=[]
    edges=[0.]
    if bpm:
        period=60/bpm
        phase,first_bar,grid=_phase(peaks,weights,dt,period,span,start)
        groove={key:_swing(pos*dt,w,phase,period) for key,pos,w in zip(BANDS,peaks,weights)}
        # For a grid whose anchor is near the beginning include its pickup in
        # the first 8-bar section instead of making a one-beat fake section.
        edges+=list(np.arange(first_bar+32*period,span,32*period))
    else:
        edges+=list(np.arange(12.,span,12.))
    edges.append(span)
    for a,b in zip(edges,edges[1:]):
        if b-a<dt:
            continue
        sec=_summary(power,peaks,dt,a,b)
        sec.update(start_seconds=round(start+a,4),end_seconds=round(start+b,4))
        if bpm:
            mask=(peaks[2]*dt>=a)&(peaks[2]*dt<b)
            sec["high_swing"]=_swing(peaks[2][mask]*dt,weights[2][mask],phase,period)
        sections.append(sec)
    return {"source":"decoded_local_reference","audio":media,"tempo":tempo,"grid":grid,
            "bands_hz":{k:[lo,min(hi,sr/2)] for k,lo,hi in zip(BANDS,EDGES,EDGES[1:])},
            "overall":_summary(power,peaks,dt,0,span),"groove":groove,"sections":sections,
            "method":"Windowed stereo power and per-band positive log-spectral flux; tempo from autocorrelation and onset phase coherence. Swing pairs observed even and odd sixteenths in the same eighth note.",
            "limitations":["Beat level may be half or double the estimate. One constant tempo and a provisional 4/4 bar phase are assumed.",
                           "Fixed eight-bar windows (or twelve-second windows without a grid) compare local density, not named song sections.",
                           "Band measurements contain mixed instruments. Swing needs repeated onset pairs; it is not a MIDI groove extraction.",
                           "Scores measure internal evidence, not calibrated probabilities. No key, stems or preset identities are inferred."]}
