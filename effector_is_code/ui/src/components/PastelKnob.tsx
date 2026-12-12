import React, { useRef } from "react";
import type { PastelPalette } from "../theme/palettes";
import type { ParamDescriptor } from "../types/plugin";
import { formatParamValue } from "../utils/format";

interface PastelKnobProps {
  param: ParamDescriptor;
  palette: PastelPalette;
  onChange: (slot: number, normalized: number) => void;
}

const START_ANGLE = -135;
const END_ANGLE = 135;
const SWEEP = END_ANGLE - START_ANGLE;

function polarToCartesian(cx: number, cy: number, r: number, angleDeg: number) {
  const rad = ((angleDeg - 90) * Math.PI) / 180;
  return {
    x: cx + r * Math.cos(rad),
    y: cy + r * Math.sin(rad)
  };
}

function describeArc(
  cx: number,
  cy: number,
  r: number,
  startAngle: number,
  endAngle: number
) {
  const start = polarToCartesian(cx, cy, r, endAngle);
  const end = polarToCartesian(cx, cy, r, startAngle);
  const largeArc = endAngle - startAngle <= 180 ? "0" : "1";
  return `M ${start.x} ${start.y} A ${r} ${r} 0 ${largeArc} 0 ${end.x} ${end.y}`;
}

export const PastelKnob: React.FC<PastelKnobProps> = ({
  param,
  palette,
  onChange
}) => {
  const dragRef = useRef<{ startY: number; startNorm: number } | null>(null);
  const norm = Math.max(0, Math.min(1, param.normalized));
  const valueAngle = START_ANGLE + norm * SWEEP;

  const trackPath = describeArc(36, 36, 27, START_ANGLE, END_ANGLE);
  const activePath =
    norm > 0.005 ? describeArc(36, 36, 27, START_ANGLE, valueAngle) : "";
  const pip = polarToCartesian(36, 36, 15, valueAngle);

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    dragRef.current = { startY: e.clientY, startNorm: norm };
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragRef.current) return;
    const sensitivity = e.shiftKey ? 520 : 155;
    const delta = (dragRef.current.startY - e.clientY) / sensitivity;
    const next = Math.max(0, Math.min(1, dragRef.current.startNorm + delta));
    onChange(param.slot, next);
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (dragRef.current) {
      e.currentTarget.releasePointerCapture(e.pointerId);
      dragRef.current = null;
    }
  };

  const handleWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    e.preventDefault();
    const step = e.shiftKey ? 0.005 : 0.03;
    const delta = e.deltaY < 0 ? step : -step;
    onChange(param.slot, Math.max(0, Math.min(1, norm + delta)));
  };

  const handleDoubleClick = () => {
    const defNorm =
      param.max > param.min
        ? (param.defaultValue - param.min) / (param.max - param.min)
        : 0;
    onChange(param.slot, defNorm);
  };

  return (
    <div className="knob-unit">
      <div
        className="knob-dial"
        role="slider"
        tabIndex={0}
        aria-label={param.name}
        aria-valuemin={param.min}
        aria-valuemax={param.max}
        aria-valuenow={param.value}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onWheel={handleWheel}
        onDoubleClick={handleDoubleClick}
        title={`${param.name}: ${formatParamValue(param)} (Drag, Shift=fine, Double-click=reset)`}
      >
        <svg viewBox="0 0 72 72" className="knob-svg">
          <path
            d={trackPath}
            fill="none"
            stroke="#EAE2D6"
            strokeWidth="5.5"
            strokeLinecap="round"
          />
          {activePath && (
            <path
              d={activePath}
              fill="none"
              stroke={palette.accent}
              strokeWidth="5.5"
              strokeLinecap="round"
            />
          )}
          <circle
            cx="36"
            cy="36"
            r="20.5"
            fill="#FFFDF9"
            stroke="#E5DCD0"
            strokeWidth="1.4"
          />
          <circle cx="36" cy="36" r="17.5" fill={palette.laneTint} />
          <circle cx={pip.x} cy={pip.y} r="3.1" fill={palette.accentDeep} />
        </svg>
      </div>
      <div className="knob-name">{param.name}</div>
      <div className="knob-value-pill">{formatParamValue(param)}</div>
    </div>
  );
};
