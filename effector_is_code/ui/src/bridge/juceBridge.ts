import type {
  CompileDiagnostic,
  PluginStateSnapshot,
  TelemetryFrame,
  ThemeId,
  VisualizerMode
} from "../types/plugin";

declare global {
  interface Window {
    __JUCE__?: {
      postMessage?: (message: string) => void;
      backend?: {
        addEventListener: (
          eventId: string,
          fn: (payload: unknown) => void
        ) => [string, number];
        removeEventListener: (handle: [string, number]) => void;
        emitEvent: (eventId: string, payload: unknown) => void;
        emitByBackend?: (eventId: string, rawJson: string) => void;
      };
    };
  }
}

function ensureJuceBackend(): boolean {
  if (typeof window === "undefined" || !window.__JUCE__?.postMessage) {
    return false;
  }
  if (!window.__JUCE__.backend) {
    const listeners = new Map<string, Map<number, (payload: unknown) => void>>();
    let nextId = 1;
    window.__JUCE__.backend = {
      addEventListener(eventId: string, fn: (payload: unknown) => void): [string, number] {
        let bucket = listeners.get(eventId);
        if (!bucket) {
          bucket = new Map();
          listeners.set(eventId, bucket);
        }
        const id = nextId++;
        bucket.set(id, fn);
        return [eventId, id];
      },
      removeEventListener([eventId, id]: [string, number]): void {
        listeners.get(eventId)?.delete(id);
      },
      emitEvent(eventId: string, payload: unknown): void {
        window.__JUCE__?.postMessage?.(
          JSON.stringify({ eventId, payload })
        );
      },
      emitByBackend(eventId: string, rawJson: string): void {
        const bucket = listeners.get(eventId);
        if (!bucket) return;
        let parsed: unknown = rawJson;
        if (typeof rawJson === "string") {
          try {
            parsed = JSON.parse(rawJson);
          } catch {
            parsed = rawJson;
          }
        }
        bucket.forEach((fn) => fn(parsed));
      }
    };
  }
  return true;
}

type StateListener = (state: PluginStateSnapshot) => void;
type TelemetryListener = (frame: TelemetryFrame) => void;

const MOCK_CMAJOR = `processor WarmPastelDrive
{
    input stream float<2> in;
    output stream float<2> out;

    input event float drive   [[ name: "Drive",   min: 0.0,   max: 24.0,  init: 7.5,  unit: "dB" ]];
    input event float tone    [[ name: "Tone",    min: 400.0, max: 16000.0, init: 6800.0, unit: "Hz" ]];
    input event float warmth  [[ name: "Warmth",  min: 0.0,   max: 100.0, init: 42.0, unit: "%" ]];
    input event float stereo  [[ name: "Width",   min: 0.0,   max: 150.0, init: 112.0, unit: "%" ]];
    input event float mode    [[ name: "Color",   min: 0.0,   max: 2.0,   init: 0.0,  step: 1.0, text: "Tape|Tube|Soft" ]];
    input event float outGain [[ name: "Output",  min: -12.0, max: 12.0,  init: 0.0,  unit: "dB" ]];

    float driveGain = 2.37f;
    float cutoff = 6800.0f;
    float warmthAmt = 0.42f;
    float width = 1.12f;
    int colorMode = 0;
    float postGain = 1.0f;
    float<2> lpState = 0.0f;

    event drive (float v)   { driveGain = std::levels::dBtoGain (v); }
    event tone (float v)    { cutoff = v; }
    event warmth (float v)  { warmthAmt = v * 0.01f; }
    event stereo (float v)  { width = v * 0.01f; }
    event mode (float v)    { colorMode = int (v + 0.5f); }
    event outGain (float v) { postGain = std::levels::dBtoGain (v); }

    void main()
    {
        loop
        {
            let alpha = clamp (cutoff / float (processor.frequency) * 4.2f, 0.01f, 0.99f);
            let driven = in * driveGain + float<2> (warmthAmt * 0.08f);
            let shaped = colorMode == 0 ? tanh (driven) : (colorMode == 1 ? tanh (driven * 1.3f) * 0.85f : driven / (1.0f + abs (driven)));
            lpState += (shaped - lpState) * alpha;
            let mid = (lpState[0] + lpState[1]) * 0.5f;
            let side = (lpState[0] - lpState[1]) * 0.5f * width;
            out <- float<2> (mid + side, mid - side) * postGain;
            advance();
        }
    }
}`;

function createMockInitialState(): PluginStateSnapshot {
  return {
    instance_id: "preview-local-01",
    label: "Insert 2 · Warm Bass",
    track_name: "Insert 2",
    effect_name: "Warm Pastel Drive",
    subtitle: "Asymmetric tape color + gentle width",
    theme: "peach",
    visualizer: "waveform",
    status: "running",
    compile_ms: 68,
    mix: 0.85,
    bypass: false,
    safety_faults: 0,
    safety_clipped: false,
    cmajor_code: MOCK_CMAJOR,
    ipc_port: 49210,
    diagnostics: [],
    xy_pads: [
      { label: "Drive × Tone", x: "drive", y: "tone", group: "Color" }
    ],
    params: [
      {
        slot: 0,
        id: "drive",
        name: "Drive",
        value: 7.5,
        normalized: 7.5 / 24,
        min: 0,
        max: 24,
        defaultValue: 7.5,
        step: 0,
        unit: "dB",
        group: "Color",
        widget: "knob",
        options: []
      },
      {
        slot: 1,
        id: "tone",
        name: "Tone",
        value: 6800,
        normalized: (6800 - 400) / (16000 - 400),
        min: 400,
        max: 16000,
        defaultValue: 6800,
        step: 0,
        unit: "Hz",
        group: "Color",
        widget: "knob",
        options: []
      },
      {
        slot: 2,
        id: "warmth",
        name: "Warmth",
        value: 42,
        normalized: 0.42,
        min: 0,
        max: 100,
        defaultValue: 42,
        step: 0,
        unit: "%",
        group: "Texture",
        widget: "knob",
        options: []
      },
      {
        slot: 3,
        id: "stereo",
        name: "Width",
        value: 112,
        normalized: 112 / 150,
        min: 0,
        max: 150,
        defaultValue: 112,
        step: 0,
        unit: "%",
        group: "Texture",
        widget: "knob",
        options: []
      },
      {
        slot: 4,
        id: "mode",
        name: "Color",
        value: 0,
        normalized: 0,
        min: 0,
        max: 2,
        defaultValue: 0,
        step: 1,
        unit: "",
        group: "Texture",
        widget: "segmented",
        options: ["Tape", "Tube", "Soft"]
      },
      {
        slot: 5,
        id: "outGain",
        name: "Output",
        value: 0,
        normalized: 0.5,
        min: -12,
        max: 12,
        defaultValue: 0,
        step: 0,
        unit: "dB",
        group: "Output",
        widget: "knob",
        options: []
      }
    ]
  };
}

class JuceBridge {
  private stateListeners = new Set<StateListener>();
  private telemetryListeners = new Set<TelemetryListener>();
  private mockState: PluginStateSnapshot = createMockInitialState();
  private mockTimer: number | null = null;
  private mockPhase = 0;
  private isNative: boolean;

  constructor() {
    this.isNative = ensureJuceBackend();
    if (this.isNative && window.__JUCE__?.backend) {
      window.__JUCE__.backend.addEventListener("stateSnapshot", (payload) => {
        if (payload && typeof payload === "object") {
          const parsed = payload as PluginStateSnapshot;
          this.stateListeners.forEach((fn) => fn(parsed));
        }
      });
      window.__JUCE__.backend.addEventListener("telemetryFrame", (payload) => {
        if (payload && typeof payload === "object") {
          const frame = payload as TelemetryFrame;
          this.telemetryListeners.forEach((fn) => fn(frame));
        }
      });
    } else {
      this.startMockTelemetry();
    }
  }

  public get nativeMode(): boolean {
    return this.isNative;
  }

  public subscribeState(listener: StateListener): () => void {
    this.stateListeners.add(listener);
    if (this.isNative) {
      this.emitNative("requestState", {});
    } else {
      listener(structuredClone(this.mockState));
    }
    return () => {
      this.stateListeners.delete(listener);
    };
  }

  public subscribeTelemetry(listener: TelemetryListener): () => void {
    this.telemetryListeners.add(listener);
    return () => {
      this.telemetryListeners.delete(listener);
    };
  }

  public setParamNormalized(slot: number, normalized: number): void {
    const clamped = Math.max(0, Math.min(1, normalized));
    if (this.isNative) {
      this.emitNative("setParam", { slot, normalized: clamped });
      return;
    }
    const target = this.mockState.params.find((p) => p.slot === slot);
    if (target) {
      let real = target.min + clamped * (target.max - target.min);
      if (target.step > 0) {
        real = Math.round(real / target.step) * target.step;
      }
      target.value = real;
      target.normalized =
        target.max > target.min
          ? (real - target.min) / (target.max - target.min)
          : 0;
      this.broadcastMockState();
    }
  }

  public setMix(value: number): void {
    const clamped = Math.max(0, Math.min(1, value));
    if (this.isNative) {
      this.emitNative("setMix", { value: clamped });
      return;
    }
    this.mockState.mix = clamped;
    this.broadcastMockState();
  }

  public setBypass(bypass: boolean): void {
    if (this.isNative) {
      this.emitNative("setBypass", { bypass });
      return;
    }
    this.mockState.bypass = bypass;
    this.broadcastMockState();
  }

  public setLabel(label: string): void {
    if (this.isNative) {
      this.emitNative("setLabel", { label });
      return;
    }
    this.mockState.label = label;
    this.broadcastMockState();
  }

  public setTheme(theme: ThemeId): void {
    if (this.isNative) {
      this.emitNative("setTheme", { theme });
      return;
    }
    this.mockState.theme = theme;
    this.broadcastMockState();
  }

  public setVisualizer(visualizer: VisualizerMode): void {
    if (this.isNative) {
      this.emitNative("setVisualizer", { visualizer });
      return;
    }
    this.mockState.visualizer = visualizer;
    this.broadcastMockState();
  }

  public compileCode(cmajorCode: string): void {
    if (this.isNative) {
      this.emitNative("compileCode", { cmajor_code: cmajorCode });
      return;
    }
    const diagnostics: CompileDiagnostic[] = [];
    if (!cmajorCode.includes("processor")) {
      diagnostics.push({
        line: 1,
        column: 1,
        message: "Expected a Cmajor 'processor' declaration."
      });
    }
    this.mockState.cmajor_code = cmajorCode;
    this.mockState.diagnostics = diagnostics;
    this.mockState.status = diagnostics.length > 0 ? "error" : "running";
    this.mockState.compile_ms = 54;
    this.broadcastMockState();
  }

  private emitNative(eventId: string, payload: unknown): void {
    window.__JUCE__?.backend?.emitEvent(eventId, payload);
  }

  private broadcastMockState(): void {
    const copy = structuredClone(this.mockState);
    this.stateListeners.forEach((fn) => fn(copy));
  }

  private startMockTelemetry(): void {
    if (this.mockTimer !== null) return;
    this.mockTimer = window.setInterval(() => {
      this.mockPhase += 0.14;
      const n = 96;
      const dryWave: number[] = [];
      const wetWave: number[] = [];
      const spectrum: number[] = [];
      const stereoL: number[] = [];
      const stereoR: number[] = [];
      const driveNorm = this.mockState.params[0]?.normalized ?? 0.3;
      const mix = this.mockState.bypass ? 0 : this.mockState.mix;

      for (let i = 0; i < n; i++) {
        const t = this.mockPhase + i * 0.13;
        const env = 0.45 + 0.35 * Math.sin(t * 0.27);
        const dry =
          (Math.sin(t) * 0.55 + Math.sin(t * 2.02) * 0.25 + Math.sin(t * 3.1) * 0.12) *
          env;
        const shaped = Math.tanh(dry * (1.2 + driveNorm * 3.6));
        const wet = dry * (1 - mix) + shaped * mix;
        dryWave.push(dry);
        wetWave.push(wet);
      }

      for (let i = 0; i < 48; i++) {
        const norm = i / 47;
        const base =
          Math.exp(-norm * 2.4) * (0.68 + 0.2 * Math.sin(this.mockPhase * 1.4 + i * 0.35));
        const harmonic =
          driveNorm * 0.35 * Math.exp(-Math.pow((norm - 0.38) * 3.4, 2));
        spectrum.push(Math.min(1, Math.max(0.03, base + harmonic)));
      }

      for (let i = 0; i < 64; i++) {
        const t = this.mockPhase * 1.7 + i * 0.18;
        const l = Math.sin(t) * 0.62 + Math.cos(t * 2.1) * 0.18;
        const r = Math.sin(t + 0.65) * 0.62 - Math.sin(t * 1.9) * 0.22;
        stereoL.push(l);
        stereoR.push(r);
      }

      const frame: TelemetryFrame = {
        dryWave,
        wetWave,
        spectrum,
        stereoL,
        stereoR,
        inputRmsDb: -14.2 + Math.sin(this.mockPhase * 0.5) * 2.4,
        outputRmsDb:
          -12.5 + driveNorm * 4.0 + Math.sin(this.mockPhase * 0.5) * 2.1,
        gainReductionDb: this.mockState.bypass ? 0 : 1.8 + driveNorm * 5.2,
        safetyClipped: false
      };
      this.telemetryListeners.forEach((fn) => fn(frame));
    }, 33);
  }
}

export const juceBridge = new JuceBridge();
