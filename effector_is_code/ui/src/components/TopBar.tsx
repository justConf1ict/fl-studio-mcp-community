import React, { useEffect, useState } from "react";
import { PALETTES, THEME_ORDER } from "../theme/palettes";
import type { PluginStateSnapshot, ThemeId } from "../types/plugin";

interface TopBarProps {
  state: PluginStateSnapshot;
  codeOpen: boolean;
  onToggleCode: () => void;
  onMixChange: (value: number) => void;
  onBypassToggle: () => void;
  onThemeChange: (theme: ThemeId) => void;
  onLabelCommit: (label: string) => void;
}

export const TopBar: React.FC<TopBarProps> = ({
  state,
  codeOpen,
  onToggleCode,
  onMixChange,
  onBypassToggle,
  onThemeChange,
  onLabelCommit
}) => {
  const [editingLabel, setEditingLabel] = useState(false);
  const [draftLabel, setDraftLabel] = useState(state.label);

  useEffect(() => {
    if (!editingLabel) {
      setDraftLabel(state.label);
    }
  }, [state.label, editingLabel]);

  const commitLabel = () => {
    setEditingLabel(false);
    const cleaned = draftLabel.trim();
    if (cleaned && cleaned !== state.label) {
      onLabelCommit(cleaned);
    } else {
      setDraftLabel(state.label);
    }
  };

  const statusText =
    state.status === "compiling"
      ? "Compiling..."
      : state.status === "error"
      ? "Compile Error"
      : state.safety_clipped || state.safety_faults > 0
      ? "Safety Guard"
      : state.bypass
      ? "Bypassed"
      : "Live";

  return (
    <header className="topbar">
      <div className="topbar-left">
        <div
          className={`track-pill status-${state.status}`}
          title="Click to rename this mixer track instance"
        >
          <span className={`status-dot dot-${state.status}`} />
          {editingLabel ? (
            <input
              className="track-label-input"
              value={draftLabel}
              autoFocus
              maxLength={40}
              onChange={(e) => setDraftLabel(e.target.value)}
              onBlur={commitLabel}
              onKeyDown={(e) => {
                if (e.key === "Enter") commitLabel();
                if (e.key === "Escape") {
                  setDraftLabel(state.label);
                  setEditingLabel(false);
                }
              }}
            />
          ) : (
            <button
              type="button"
              className="track-label-btn"
              onClick={() => setEditingLabel(true)}
            >
              {state.label || state.track_name || "Mixer Instance"}
            </button>
          )}
        </div>

        <div className="effect-heading">
          <div className="effect-title-row">
            <h1 className="effect-title">{state.effect_name || "EffectorIsCode"}</h1>
            <span className={`mini-badge badge-${state.status}`}>{statusText}</span>
          </div>
          {state.subtitle && <p className="effect-subtitle">{state.subtitle}</p>}
        </div>
      </div>

      <div className="topbar-right">
        <div className="theme-dots" role="group" aria-label="Pastel color theme">
          {THEME_ORDER.map((id) => {
            const p = PALETTES[id];
            const active = state.theme === id;
            return (
              <button
                key={id}
                type="button"
                className={`theme-dot ${active ? "active" : ""}`}
                style={{ backgroundColor: p.accent }}
                title={`${p.label} theme`}
                aria-label={`${p.label} theme`}
                onClick={() => onThemeChange(id)}
              />
            );
          })}
        </div>

        <div className="mix-pill" title="Global dry / wet mix">
          <span className="mix-label">Mix</span>
          <input
            type="range"
            min={0}
            max={100}
            value={Math.round(state.mix * 100)}
            onChange={(e) => onMixChange(Number(e.target.value) / 100)}
            className="mix-slider"
          />
          <span className="mix-value">{Math.round(state.mix * 100)}%</span>
        </div>

        <button
          type="button"
          className={`pill-btn ${state.bypass ? "pill-btn-active-warn" : ""}`}
          onClick={onBypassToggle}
          title="Bypass effect processing"
        >
          {state.bypass ? "Bypassed" : "Active"}
        </button>

        <button
          type="button"
          className={`pill-btn code-toggle ${codeOpen ? "pill-btn-active" : ""}`}
          onClick={onToggleCode}
          title="Inspect or edit Cmajor DSP code"
        >
          {"</>"} Code
        </button>
      </div>
    </header>
  );
};
