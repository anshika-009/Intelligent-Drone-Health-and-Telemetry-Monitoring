import { Eyebrow, Sparkline, StatusPill } from "./common";
import type { AiBlock } from "../types";

const FEATURE_LABELS: Record<string, string> = {
  vibration_g: "Vibration (g)",
  motor_spread: "Motor output spread",
  temperature_slope_per_min: "Temperature rise (°C/min)",
  signal_mean: "Signal strength",
  cell_voltage_mean: "Battery voltage per cell (V)",
  cell_voltage_slope_per_min: "Voltage drop rate (V/min)",
  battery_current_mean: "Battery current (A)",
  gps_sats_min: "GPS satellites (min)",
  ground_speed_mean: "Ground speed (m/s)",
};

const RULES_ONLY_REASON: Record<string, string> = {
  stale: "telemetry is stale",
  no_data: "no telemetry yet",
  disabled: "the AI is switched off",
  error: "the AI hit an error",
};

export function featureLabel(name: string) {
  return FEATURE_LABELS[name] ?? name;
}

function pill(ai: AiBlock): { label: string; tone: "green" | "amber" | "red" | "blue" | "gray" } {
  if (ai.status === "warming_up") {
    const pct = Math.round((ai.warmup_progress ?? 0) * 100);
    return { label: `LEARNING BASELINE ${pct}%`, tone: "blue" };
  }
  if (ai.status !== "ok") return { label: "RULES ONLY", tone: "gray" };
  if (ai.level === "anomaly") return { label: "ANOMALY", tone: "red" };
  if (ai.level === "watch") return { label: "WATCH", tone: "amber" };
  return { label: "NORMAL", tone: "green" };
}

export function AiInsightsPanel({
  ai,
  history,
}: {
  ai: AiBlock | null;
  history: number[];
}) {
  const p = ai ? pill(ai) : { label: "UNAVAILABLE", tone: "gray" as const };
  const scorePct = ai && ai.score !== null ? Math.round(ai.score * 100) : null;
  const tone = ai?.level === "anomaly" ? "red" : ai?.level === "watch" ? "amber" : "green";

  return (
    <section className="ai-panel panel" aria-label="AI insights">
      <div className="panel-head">
        <div>
          <Eyebrow>AI INSIGHTS / SHADOW MODE</Eyebrow>
          <h3>Anomaly watch</h3>
        </div>
        <StatusPill label={p.label} tone={p.tone} />
      </div>
      <p className="ai-note">
        Informational only. Rule alerts and the health score are unchanged and
        always take priority.
      </p>

      {!ai && (
        <p className="ai-fallback">AI status is unavailable. Rules are in control.</p>
      )}

      {ai && ai.status !== "ok" && ai.status !== "warming_up" && (
        <p className="ai-fallback">
          Using rules only: {RULES_ONLY_REASON[ai.status] ?? ai.status}.
          {ai.error ? ` (${ai.error})` : ""}
        </p>
      )}

      {ai && ai.status === "ok" && scorePct !== null && (
        <div className="ai-body">
          <div className="ai-score">
            <strong>
              {scorePct}
              <small>/100</small>
            </strong>
            <span>anomaly score</span>
            <div
              className={`ai-meter ${tone}`}
              role="meter"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={scorePct}
              aria-label={`AI anomaly score ${scorePct} out of 100`}
            >
              <span style={{ width: `${scorePct}%` }} />
            </div>
            {history.length > 1 && (
              <div className="ai-trend" aria-label="Anomaly score trend">
                <Sparkline points={history} color="#2364a1" />
              </div>
            )}
          </div>
          <div className="ai-why">
            <h4>Why</h4>
            {ai.top_features.length === 0 ? (
              <p className="ai-muted">Nothing is deviating from this flight's baseline.</p>
            ) : (
              <ul>
                {ai.top_features.map((f) => (
                  <li key={f.feature}>
                    <strong>{featureLabel(f.feature)}</strong>
                    <span>
                      {f.value} vs {f.baseline} baseline ({Math.abs(f.z).toFixed(1)}σ{" "}
                      {f.z >= 0 ? "above" : "below"})
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}

      {ai && (
        <div className="ai-model">
          <span>
            Model: <strong>{ai.model.name}</strong>
            {ai.model.version ? ` v${ai.model.version}` : ""}
            {ai.model.kind ? ` · ${ai.model.kind}` : ""}
          </span>
          {ai.model.trained_on && <span>Trained on: {ai.model.trained_on}</span>}
          {ai.model.limits?.[0] && <span>Limit: {ai.model.limits[0]}</span>}
          {ai.note && <span>{ai.note}</span>}
        </div>
      )}
    </section>
  );
}
