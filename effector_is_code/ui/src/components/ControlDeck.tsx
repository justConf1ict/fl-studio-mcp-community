import React from "react";
import type { PastelPalette } from "../theme/palettes";
import type { ParamDescriptor, XyPadSpec } from "../types/plugin";
import { PastelKnob } from "./PastelKnob";
import { PillSwitch } from "./PillSwitch";
import { XyPad } from "./XyPad";

interface ControlDeckProps {
  params: ParamDescriptor[];
  xyPads: XyPadSpec[];
  palette: PastelPalette;
  onParamChange: (slot: number, normalized: number) => void;
}

interface LaneGroup {
  name: string;
  pads: { label: string; paramX: ParamDescriptor; paramY: ParamDescriptor }[];
  knobs: ParamDescriptor[];
  switches: ParamDescriptor[];
}

export const ControlDeck: React.FC<ControlDeckProps> = ({
  params,
  xyPads,
  palette,
  onParamChange
}) => {
  if (params.length === 0) {
    return (
      <section className="empty-deck">
        <div className="empty-card">
          <span
            className="empty-pill"
            style={{ backgroundColor: palette.accentSoft, color: palette.accentDeep }}
          >
            Ready for AI DSP
          </span>
          <h2>Drop an effect with your AI Agent</h2>
          <p>
            Audio is passing through cleanly. Ask your Agent to write a custom Cmajor
            effect for this mixer track, or click <code>&lt;/&gt; Code</code> to edit
            directly.
          </p>
        </div>
      </section>
    );
  }

  const byId = new Map<string, ParamDescriptor>();
  for (const p of params) {
    byId.set(p.id.toLowerCase(), p);
    byId.set(p.name.toLowerCase(), p);
  }

  const resolvedPads: {
    label: string;
    group: string;
    paramX: ParamDescriptor;
    paramY: ParamDescriptor;
  }[] = [];
  const consumedByPad = new Set<number>();

  for (const spec of xyPads) {
    const px = byId.get(spec.x.toLowerCase());
    const py = byId.get(spec.y.toLowerCase());
    if (px && py && px.slot !== py.slot) {
      resolvedPads.push({
        label: spec.label || `${px.name} × ${py.name}`,
        group: spec.group || px.group || "Morph",
        paramX: px,
        paramY: py
      });
      consumedByPad.add(px.slot);
      consumedByPad.add(py.slot);
    }
  }

  const laneMap = new Map<string, LaneGroup>();
  const ensureLane = (name: string): LaneGroup => {
    const key = name.trim() || "Controls";
    let lane = laneMap.get(key);
    if (!lane) {
      lane = { name: key, pads: [], knobs: [], switches: [] };
      laneMap.set(key, lane);
    }
    return lane;
  };

  for (const pad of resolvedPads) {
    ensureLane(pad.group).pads.push({
      label: pad.label,
      paramX: pad.paramX,
      paramY: pad.paramY
    });
  }

  for (const p of params) {
    if (consumedByPad.has(p.slot)) continue;
    const lane = ensureLane(p.group || "Controls");
    const isDiscrete =
      p.widget === "toggle" ||
      p.widget === "segmented" ||
      (p.options && p.options.length > 0 && p.options.length <= 5);
    if (isDiscrete) {
      lane.switches.push(p);
    } else {
      lane.knobs.push(p);
    }
  }

  const lanes = Array.from(laneMap.values());

  return (
    <section
      className={`control-deck lanes-${Math.min(3, Math.max(1, lanes.length))}`}
    >
      {lanes.map((lane) => (
        <div
          key={lane.name}
          className="lane-card"
          style={{ backgroundColor: palette.laneTint }}
        >
          <div className="lane-header">
            <span
              className="lane-badge-dot"
              style={{ backgroundColor: palette.accent }}
            />
            <span className="lane-title">{lane.name}</span>
          </div>

          <div className="lane-body">
            {lane.pads.map((pad) => (
              <XyPad
                key={`${pad.paramX.slot}-${pad.paramY.slot}`}
                label={pad.label}
                paramX={pad.paramX}
                paramY={pad.paramY}
                palette={palette}
                onChange={onParamChange}
              />
            ))}

            {lane.knobs.length > 0 && (
              <div className="knob-grid">
                {lane.knobs.map((param) => (
                  <PastelKnob
                    key={param.slot}
                    param={param}
                    palette={palette}
                    onChange={onParamChange}
                  />
                ))}
              </div>
            )}

            {lane.switches.length > 0 && (
              <div className="switch-stack">
                {lane.switches.map((param) => (
                  <PillSwitch
                    key={param.slot}
                    param={param}
                    palette={palette}
                    onChange={onParamChange}
                  />
                ))}
              </div>
            )}
          </div>
        </div>
      ))}
    </section>
  );
};
