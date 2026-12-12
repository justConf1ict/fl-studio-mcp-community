import React from "react";
import type { PastelPalette } from "../theme/palettes";
import type { ParamDescriptor } from "../types/plugin";

interface PillSwitchProps {
  param: ParamDescriptor;
  palette: PastelPalette;
  onChange: (slot: number, normalized: number) => void;
}

export const PillSwitch: React.FC<PillSwitchProps> = ({
  param,
  palette,
  onChange
}) => {
  const options =
    param.options && param.options.length > 0
      ? param.options
      : ["Off", "On"];
  const activeIdx = Math.max(
    0,
    Math.min(options.length - 1, Math.round(param.value - param.min))
  );

  const selectIndex = (idx: number) => {
    const denom = Math.max(1, options.length - 1);
    onChange(param.slot, idx / denom);
  };

  return (
    <div className="switch-unit">
      <div className="switch-label">{param.name}</div>
      <div className="segmented-track" role="radiogroup" aria-label={param.name}>
        {options.map((label, idx) => {
          const active = idx === activeIdx;
          return (
            <button
              key={label}
              type="button"
              role="radio"
              aria-checked={active}
              className={`segmented-btn ${active ? "active" : ""}`}
              style={
                active
                  ? {
                      backgroundColor: palette.accent,
                      color: "#FFFDF9",
                      boxShadow: `0 2px 6px ${palette.accentGlow}`
                    }
                  : undefined
              }
              onClick={() => selectIndex(idx)}
            >
              {label}
            </button>
          );
        })}
      </div>
    </div>
  );
};
