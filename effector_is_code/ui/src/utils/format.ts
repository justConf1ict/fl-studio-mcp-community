import type { ParamDescriptor } from "../types/plugin";

export function formatParamValue(param: ParamDescriptor): string {
  if (param.options && param.options.length > 0) {
    const idx = Math.max(
      0,
      Math.min(param.options.length - 1, Math.round(param.value - param.min))
    );
    return param.options[idx];
  }

  const unit = param.unit?.trim() ?? "";
  const v = param.value;

  if (unit.toLowerCase() === "hz") {
    if (Math.abs(v) >= 1000) {
      return `${(v / 1000).toFixed(2)} kHz`;
    }
    return `${Math.round(v)} Hz`;
  }

  if (unit === "dB") {
    const sign = v > 0.05 ? "+" : "";
    return `${sign}${v.toFixed(1)} dB`;
  }

  if (unit === "%") {
    return `${Math.round(v)}%`;
  }

  if (unit === "ms") {
    return v >= 100 ? `${Math.round(v)} ms` : `${v.toFixed(1)} ms`;
  }

  if (param.step >= 1) {
    return unit ? `${Math.round(v)} ${unit}` : `${Math.round(v)}`;
  }

  const decimals = Math.abs(param.max - param.min) <= 4 ? 2 : 1;
  return unit ? `${v.toFixed(decimals)} ${unit}` : v.toFixed(decimals);
}

export function formatDb(db: number): string {
  if (!Number.isFinite(db) || db <= -60) return "-inf";
  return `${db >= 0 ? "+" : ""}${db.toFixed(1)} dB`;
}
