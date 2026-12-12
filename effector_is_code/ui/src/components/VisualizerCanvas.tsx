import React, { useEffect, useRef } from "react";
import type { PastelPalette } from "../theme/palettes";
import type { TelemetryFrame, VisualizerMode } from "../types/plugin";
import { formatDb } from "../utils/format";

interface VisualizerCanvasProps {
  mode: VisualizerMode;
  palette: PastelPalette;
  bypass: boolean;
  telemetry: TelemetryFrame | null;
  onModeChange: (mode: VisualizerMode) => void;
}

const MODES: { id: VisualizerMode; label: string }[] = [
  { id: "waveform", label: "Wave" },
  { id: "spectrum", label: "Spec" },
  { id: "dynamics", label: "Dyn" },
  { id: "stereo", label: "Field" }
];

export const VisualizerCanvas: React.FC<VisualizerCanvasProps> = ({
  mode,
  palette,
  bypass,
  telemetry,
  onModeChange
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const historyRef = useRef<{ dry: number[]; wet: number[]; gr: number[] }>({
    dry: new Array(140).fill(0),
    wet: new Array(140).fill(0),
    gr: new Array(140).fill(0)
  });

  useEffect(() => {
    if (!telemetry) return;
    const h = historyRef.current;
    const dryPeak = telemetry.dryWave.reduce((m, v) => Math.max(m, Math.abs(v)), 0);
    const wetPeak = telemetry.wetWave.reduce((m, v) => Math.max(m, Math.abs(v)), 0);
    h.dry.push(dryPeak);
    h.wet.push(wetPeak);
    h.gr.push(Math.min(1, Math.max(0, telemetry.gainReductionDb / 18)));
    if (h.dry.length > 140) h.dry.shift();
    if (h.wet.length > 140) h.wet.shift();
    if (h.gr.length > 140) h.gr.shift();
  }, [telemetry]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const width = Math.max(10, Math.floor(rect.width));
    const height = Math.max(10, Math.floor(rect.height));

    if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
      canvas.width = width * dpr;
      canvas.height = height * dpr;
    }

    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, width, height);

    // Soft pastel gridlines
    ctx.strokeStyle = "rgba(125, 116, 105, 0.11)";
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 5]);
    const rows = 3;
    for (let r = 1; r <= rows; r++) {
      const y = (height / (rows + 1)) * r;
      ctx.beginPath();
      ctx.moveTo(12, y);
      ctx.lineTo(width - 12, y);
      ctx.stroke();
    }
    ctx.setLineDash([]);

    const padX = 14;
    const drawW = width - padX * 2;
    const midY = height * 0.52;

    if (!telemetry) {
      ctx.fillStyle = "rgba(125, 116, 105, 0.45)";
      ctx.font = '500 12px "Segoe UI", system-ui, sans-serif';
      ctx.textAlign = "center";
      ctx.fillText("Listening for audio...", width / 2, midY + 4);
      ctx.restore();
      return;
    }

    if (mode === "waveform") {
      const drawSmoothWave = (
        samples: number[],
        stroke: string,
        fillTop: string | null,
        lineW: number
      ) => {
        if (samples.length < 2) return;
        const step = drawW / (samples.length - 1);
        const amp = height * 0.36;

        ctx.beginPath();
        for (let i = 0; i < samples.length; i++) {
          const x = padX + i * step;
          const y = midY - Math.max(-1, Math.min(1, samples[i])) * amp;
          if (i === 0) ctx.moveTo(x, y);
          else {
            const prevX = padX + (i - 1) * step;
            const prevY = midY - Math.max(-1, Math.min(1, samples[i - 1])) * amp;
            const cx = (prevX + x) * 0.5;
            ctx.quadraticCurveTo(prevX, prevY, cx, (prevY + y) * 0.5);
          }
        }
        const lastX = padX + (samples.length - 1) * step;
        const lastY =
          midY - Math.max(-1, Math.min(1, samples[samples.length - 1])) * amp;
        ctx.lineTo(lastX, lastY);

        ctx.strokeStyle = stroke;
        ctx.lineWidth = lineW;
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        ctx.stroke();

        if (fillTop) {
          ctx.lineTo(lastX, height);
          ctx.lineTo(padX, height);
          ctx.closePath();
          const grad = ctx.createLinearGradient(0, height * 0.12, 0, height);
          grad.addColorStop(0, fillTop);
          grad.addColorStop(1, palette.waveFillBottom);
          ctx.fillStyle = grad;
          ctx.fill();
        }
      };

      // Autochroma-style soft rolling envelope backdrop
      const hist = historyRef.current.wet;
      const barW = drawW / hist.length;
      ctx.fillStyle = palette.accentSoft;
      for (let i = 0; i < hist.length; i++) {
        const barH = Math.max(2, hist[i] * height * 0.65);
        const x = padX + i * barW;
        const y = midY - barH * 0.5;
        ctx.beginPath();
        ctx.roundRect(x, y, Math.max(1.5, barW - 1.5), barH, 3);
        ctx.fill();
      }

      drawSmoothWave(telemetry.dryWave, palette.waveDry, null, 1.6);
      drawSmoothWave(
        telemetry.wetWave,
        bypass ? "rgba(140,132,124,0.65)" : palette.waveWet,
        bypass ? null : palette.waveFillTop,
        2.5
      );
    } else if (mode === "spectrum") {
      const bins = telemetry.spectrum;
      if (bins.length > 1) {
        const step = drawW / (bins.length - 1);
        ctx.beginPath();
        for (let i = 0; i < bins.length; i++) {
          const x = padX + i * step;
          const y = height - 14 - Math.max(0, Math.min(1, bins[i])) * (height - 28);
          if (i === 0) ctx.moveTo(x, y);
          else {
            const prevX = padX + (i - 1) * step;
            const prevY =
              height - 14 - Math.max(0, Math.min(1, bins[i - 1])) * (height - 28);
            ctx.quadraticCurveTo(prevX, prevY, (prevX + x) * 0.5, (prevY + y) * 0.5);
          }
        }
        const lastX = padX + (bins.length - 1) * step;
        ctx.strokeStyle = bypass ? "rgba(140,132,124,0.65)" : palette.waveWet;
        ctx.lineWidth = 2.4;
        ctx.stroke();

        ctx.lineTo(lastX, height - 10);
        ctx.lineTo(padX, height - 10);
        ctx.closePath();

        const grad = ctx.createLinearGradient(0, 10, 0, height);
        grad.addColorStop(0, palette.waveFillTop);
        grad.addColorStop(1, palette.waveFillBottom);
        ctx.fillStyle = grad;
        ctx.fill();
      }
    } else if (mode === "dynamics") {
      const h = historyRef.current;
      const step = drawW / (h.wet.length - 1);

      // Output envelope ribbon
      ctx.beginPath();
      for (let i = 0; i < h.wet.length; i++) {
        const x = padX + i * step;
        const y = height - 14 - Math.min(1, h.wet[i]) * (height - 30);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.lineTo(padX + drawW, height - 10);
      ctx.lineTo(padX, height - 10);
      ctx.closePath();
      ctx.fillStyle = palette.accentSoft;
      ctx.fill();
      ctx.strokeStyle = palette.waveWet;
      ctx.lineWidth = 2;
      ctx.stroke();

      // Gain reduction ribbon hanging from top
      ctx.beginPath();
      ctx.moveTo(padX, 10);
      for (let i = 0; i < h.gr.length; i++) {
        const x = padX + i * step;
        const y = 10 + h.gr[i] * (height * 0.52);
        ctx.lineTo(x, y);
      }
      ctx.lineTo(padX + drawW, 10);
      ctx.closePath();
      ctx.fillStyle = palette.accentGlow;
      ctx.fill();
    } else if (mode === "stereo") {
      const cx = width * 0.5;
      const cy = height * 0.52;
      const radius = Math.min(width, height) * 0.4;

      // Soft goniometer circle
      ctx.strokeStyle = "rgba(125, 116, 105, 0.16)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(cx, cy, radius, 0, Math.PI * 2);
      ctx.stroke();

      const len = Math.min(telemetry.stereoL.length, telemetry.stereoR.length);
      for (let i = 0; i < len; i++) {
        const l = telemetry.stereoL[i];
        const r = telemetry.stereoR[i];
        const side = (l - r) * 0.707;
        const mid = (l + r) * 0.707;
        const x = cx + side * radius;
        const y = cy - mid * radius;
        const alpha = 0.25 + (i / Math.max(1, len)) * 0.65;
        ctx.fillStyle = bypass
          ? `rgba(140, 132, 124, ${alpha})`
          : palette.accent;
        ctx.globalAlpha = alpha;
        ctx.beginPath();
        ctx.arc(x, y, 2.3, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.globalAlpha = 1;
    }

    ctx.restore();
  }, [telemetry, mode, palette, bypass]);

  return (
    <section className="visualizer-card">
      <canvas ref={canvasRef} className="visualizer-canvas" />

      <div className="visualizer-overlay-left">
        <div className="viz-mode-pills">
          {MODES.map((m) => (
            <button
              key={m.id}
              type="button"
              className={`viz-pill ${mode === m.id ? "active" : ""}`}
              onClick={() => onModeChange(m.id)}
            >
              {m.label}
            </button>
          ))}
        </div>
      </div>

      <div className="visualizer-overlay-right">
        <div className="meter-pill">
          <span className="meter-tag">IN</span>
          <span className="meter-num">
            {formatDb(telemetry?.inputRmsDb ?? -90)}
          </span>
        </div>
        <div className="meter-pill">
          <span className="meter-tag">OUT</span>
          <span className="meter-num">
            {formatDb(telemetry?.outputRmsDb ?? -90)}
          </span>
        </div>
      </div>
    </section>
  );
};
