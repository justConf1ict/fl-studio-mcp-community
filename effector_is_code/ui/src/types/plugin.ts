export type ThemeId = "peach" | "mint" | "sky" | "lavender" | "butter" | "rose";

export type VisualizerMode = "waveform" | "spectrum" | "dynamics" | "stereo";

export type WidgetKind = "knob" | "toggle" | "segmented";

export interface ParamDescriptor {
  slot: number;
  id: string;
  name: string;
  value: number;
  normalized: number;
  min: number;
  max: number;
  defaultValue: number;
  step: number;
  unit: string;
  group: string;
  widget: WidgetKind;
  options: string[];
}

export interface XyPadSpec {
  label: string;
  x: string;
  y: string;
  group?: string;
}

export interface UiManifest {
  effect_name: string;
  subtitle: string;
  theme: ThemeId;
  visualizer: VisualizerMode;
  xy_pads: XyPadSpec[];
  groups: Record<string, string>;
}

export interface CompileDiagnostic {
  line: number;
  column: number;
  message: string;
}

export interface PluginStateSnapshot {
  instance_id: string;
  label: string;
  track_name: string;
  effect_name: string;
  subtitle: string;
  theme: ThemeId;
  visualizer: VisualizerMode;
  status: "running" | "compiling" | "error" | "safety_active";
  compile_ms: number;
  mix: number;
  bypass: boolean;
  safety_faults: number;
  safety_clipped: boolean;
  cmajor_code: string;
  params: ParamDescriptor[];
  xy_pads: XyPadSpec[];
  diagnostics: CompileDiagnostic[];
  ipc_port: number;
}

export interface TelemetryFrame {
  dryWave: number[];
  wetWave: number[];
  spectrum: number[];
  stereoL: number[];
  stereoR: number[];
  inputRmsDb: number;
  outputRmsDb: number;
  gainReductionDb: number;
  safetyClipped: boolean;
}
