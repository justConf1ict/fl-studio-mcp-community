import React, { useEffect, useState } from "react";
import type { PastelPalette } from "../theme/palettes";
import type { CompileDiagnostic } from "../types/plugin";

interface CodeDrawerProps {
  open: boolean;
  code: string;
  compileMs: number;
  status: string;
  diagnostics: CompileDiagnostic[];
  palette: PastelPalette;
  onClose: () => void;
  onCompile: (code: string) => void;
}

export const CodeDrawer: React.FC<CodeDrawerProps> = ({
  open,
  code,
  compileMs,
  status,
  diagnostics,
  palette,
  onClose,
  onCompile
}) => {
  const [draft, setDraft] = useState(code);
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    setDraft(code);
    setDirty(false);
  }, [code]);

  if (!open) return null;

  return (
    <aside className="code-drawer-backdrop" onClick={onClose}>
      <div
        className="code-drawer"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-label="Cmajor DSP code editor"
      >
        <div className="code-drawer-header">
          <div>
            <h2 className="code-drawer-title">Cmajor DSP Source</h2>
            <span className="code-drawer-meta">
              {status === "compiling"
                ? "Compiling..."
                : compileMs > 0
                ? `Last build: ${compileMs} ms`
                : "Ready"}
            </span>
          </div>
          <div className="code-drawer-actions">
            <button
              type="button"
              className="compile-btn"
              style={{
                backgroundColor: palette.accent,
                boxShadow: `0 2px 8px ${palette.accentGlow}`
              }}
              onClick={() => onCompile(draft)}
            >
              {dirty ? "Compile & Swap *" : "Compile & Swap"}
            </button>
            <button
              type="button"
              className="pill-btn"
              onClick={onClose}
            >
              Close
            </button>
          </div>
        </div>

        {diagnostics.length > 0 && (
          <div className="diag-list">
            {diagnostics.map((d, i) => (
              <div key={i} className="diag-item">
                <span className="diag-loc">
                  L{d.line}:{d.column}
                </span>
                <span className="diag-msg">{d.message}</span>
              </div>
            ))}
          </div>
        )}

        <textarea
          className="code-editor"
          value={draft}
          spellCheck={false}
          onChange={(e) => {
            setDraft(e.target.value);
            setDirty(true);
          }}
          onKeyDown={(e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
              e.preventDefault();
              onCompile(draft);
            }
          }}
        />

        <div className="code-drawer-footer">
          Tip: Press <kbd>Ctrl</kbd> + <kbd>Enter</kbd> to hot-swap DSP with a 15ms
          click-free crossfade.
        </div>
      </div>
    </aside>
  );
};
