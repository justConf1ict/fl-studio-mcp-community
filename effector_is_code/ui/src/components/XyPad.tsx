import React, { useRef, useState } from "react";
import type { PastelPalette } from "../theme/palettes";
import type { ParamDescriptor } from "../types/plugin";
import { formatParamValue } from "../utils/format";

interface XyPadProps {
  label: string;
  paramX: ParamDescriptor;
  paramY: ParamDescriptor;
  palette: PastelPalette;
  onChange: (slot: number, normalized: number) => void;
}

export const XyPad: React.FC<XyPadProps> = ({
  label,
  paramX,
  paramY,
  palette,
  onChange
}) => {
  const padRef = useRef<HTMLDivElement | null>(null);
  const [dragging, setDragging] = useState(false);
  const [trail, setTrail] = useState<{ x: number; y: number }[]>([]);

  const nx = Math.max(0, Math.min(1, paramX.normalized));
  const ny = Math.max(0, Math.min(1, paramY.normalized));

  const updateFromPointer = (clientX: number, clientY: number) => {
    const el = padRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const nextX = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    const nextY = Math.max(
      0,
      Math.min(1, 1 - (clientY - rect.top) / rect.height)
    );
    onChange(paramX.slot, nextX);
    onChange(paramY.slot, nextY);
    setTrail((prev) => [...prev.slice(-9), { x: nextX, y: nextY }]);
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    setDragging(true);
    updateFromPointer(e.clientX, e.clientY);
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragging) return;
    updateFromPointer(e.clientX, e.clientY);
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (dragging) {
      e.currentTarget.releasePointerCapture(e.pointerId);
      setDragging(false);
    }
  };

  const handleDoubleClick = () => {
    const defX =
      paramX.max > paramX.min
        ? (paramX.defaultValue - paramX.min) / (paramX.max - paramX.min)
        : 0.5;
    const defY =
      paramY.max > paramY.min
        ? (paramY.defaultValue - paramY.min) / (paramY.max - paramY.min)
        : 0.5;
    onChange(paramX.slot, defX);
    onChange(paramY.slot, defY);
  };

  return (
    <div className="xypad-unit">
      <div className="xypad-header">
        <span className="xypad-title">{label}</span>
        <span className="xypad-readout">
          {formatParamValue(paramX)} · {formatParamValue(paramY)}
        </span>
      </div>
      <div
        ref={padRef}
        className={`xypad-surface ${dragging ? "dragging" : ""}`}
        style={{
          background: `radial-gradient(circle at ${nx * 100}% ${(1 - ny) * 100}%, ${palette.accentSoft} 0%, ${palette.laneTint} 70%)`
        }}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onDoubleClick={handleDoubleClick}
        title="Drag to morph two parameters together (Double-click to reset)"
      >
        <div className="xypad-grid-h" />
        <div className="xypad-grid-v" />

        {trail.map((pt, idx) => (
          <span
            key={idx}
            className="xypad-trail-dot"
            style={{
              left: `${pt.x * 100}%`,
              top: `${(1 - pt.y) * 100}%`,
              backgroundColor: palette.accent,
              opacity: ((idx + 1) / trail.length) * 0.28
            }}
          />
        ))}

        <div
          className="xypad-cross-h"
          style={{
            top: `${(1 - ny) * 100}%`,
            borderColor: palette.accentMid
          }}
        />
        <div
          className="xypad-cross-v"
          style={{
            left: `${nx * 100}%`,
            borderColor: palette.accentMid
          }}
        />

        <div
          className="xypad-puck"
          style={{
            left: `${nx * 100}%`,
            top: `${(1 - ny) * 100}%`,
            backgroundColor: palette.accent,
            boxShadow: `0 0 0 5px ${palette.accentGlow}, 0 3px 8px rgba(46,42,37,0.16)`
          }}
        />

        <span className="xypad-axis-x">{paramX.name} →</span>
        <span className="xypad-axis-y">↑ {paramY.name}</span>
      </div>
    </div>
  );
};
