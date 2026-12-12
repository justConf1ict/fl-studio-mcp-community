import React, { useEffect, useState } from "react";
import { juceBridge } from "./bridge/juceBridge";
import { CodeDrawer } from "./components/CodeDrawer";
import { ControlDeck } from "./components/ControlDeck";
import { TopBar } from "./components/TopBar";
import { VisualizerCanvas } from "./components/VisualizerCanvas";
import { resolvePalette } from "./theme/palettes";
import type { PluginStateSnapshot, TelemetryFrame } from "./types/plugin";

export const App: React.FC = () => {
  const [state, setState] = useState<PluginStateSnapshot | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryFrame | null>(null);
  const [codeOpen, setCodeOpen] = useState(false);

  useEffect(() => {
    const unsubState = juceBridge.subscribeState(setState);
    const unsubTel = juceBridge.subscribeTelemetry(setTelemetry);
    return () => {
      unsubState();
      unsubTel();
    };
  }, []);

  if (!state) {
    return (
      <div className="shell shell-loading">
        <div className="loading-pill">Waking EffectorIsCode...</div>
      </div>
    );
  }

  const palette = resolvePalette(state.theme);

  return (
    <div
      className={`shell ${state.bypass ? "is-bypassed" : ""}`}
      style={
        {
          "--accent": palette.accent,
          "--accent-soft": palette.accentSoft,
          "--accent-mid": palette.accentMid,
          "--accent-deep": palette.accentDeep,
          "--accent-glow": palette.accentGlow,
          "--lane-tint": palette.laneTint
        } as React.CSSProperties
      }
    >
      <TopBar
        state={state}
        codeOpen={codeOpen}
        onToggleCode={() => setCodeOpen((v) => !v)}
        onMixChange={(v) => juceBridge.setMix(v)}
        onBypassToggle={() => juceBridge.setBypass(!state.bypass)}
        onThemeChange={(theme) => juceBridge.setTheme(theme)}
        onLabelCommit={(label) => juceBridge.setLabel(label)}
      />

      <main className="main-stage">
        <VisualizerCanvas
          mode={state.visualizer}
          palette={palette}
          bypass={state.bypass}
          telemetry={telemetry}
          onModeChange={(mode) => juceBridge.setVisualizer(mode)}
        />

        <ControlDeck
          params={state.params}
          xyPads={state.xy_pads}
          palette={palette}
          onParamChange={(slot, norm) => juceBridge.setParamNormalized(slot, norm)}
        />
      </main>

      <footer className="statusbar">
        <span>
          EffectorIsCode · ID <code>{state.instance_id.slice(0, 8)}</code>
          {state.ipc_port > 0 ? ` · MCP :${state.ipc_port}` : ""}
        </span>
        <span>
          {state.safety_faults > 0
            ? `Safety guard sanitized ${state.safety_faults} non-finite sample(s)`
            : state.compile_ms > 0
            ? `Cmajor JIT ready (${state.compile_ms} ms)`
            : "Cmajor JIT ready"}
        </span>
      </footer>

      <CodeDrawer
        open={codeOpen}
        code={state.cmajor_code}
        compileMs={state.compile_ms}
        status={state.status}
        diagnostics={state.diagnostics}
        palette={palette}
        onClose={() => setCodeOpen(false)}
        onCompile={(code) => juceBridge.compileCode(code)}
      />
    </div>
  );
};
