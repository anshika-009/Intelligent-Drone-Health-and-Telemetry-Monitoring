import { ThumbsDown, ThumbsUp } from "lucide-react";
import { useState } from "react";
import { Eyebrow, Sparkline, StatusPill } from "./common";
import type { AiBlock, FeedbackVote } from "../types";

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

export function AiAdvisoryNotice({ ai }: { ai: AiBlock | null }) {
  if (!ai || ai.mode !== "advisory" || !ai.advisory) return null;
  const adv = ai.advisory;
  const top = adv.top_features[0];
  return (
    <aside className="ai-advisory-card" aria-label="AI early warning">
      <div className="ai-advisory-head">
        <StatusPill label="EARLY WARNING (AI)" tone="amber" />
        <span className="ai-advisory-meta">
          Score {Math.round(adv.score * 100)}/100 · {adv.model}
        </span>
      </div>
      <h4>{adv.title}</h4>
      <p>
        Advisory signal only — separate from deterministic rule alerts and never
        CRITICAL.
        {top
          ? ` Top driver: ${featureLabel(top.feature)} (${Math.abs(top.z).toFixed(1)}σ).`
          : ""}
      </p>
    </aside>
  );
}

export function AiInsightsPanel({
  ai,
  history,
  onFeedback,
}: {
  ai: AiBlock | null;
  history: number[];
  onFeedback?: (vote: FeedbackVote, note?: string) => Promise<void> | void;
}) {
  const [note, setNote] = useState("");
  const [savedVote, setSavedVote] = useState<FeedbackVote | null>(null);
  const [saving, setSaving] = useState(false);

  const p = ai ? pill(ai) : { label: "UNAVAILABLE", tone: "gray" as const };
  const scorePct = ai && ai.score !== null ? Math.round(ai.score * 100) : null;
  const tone = ai?.level === "anomaly" ? "red" : ai?.level === "watch" ? "amber" : "green";

  const handleVote = async (vote: FeedbackVote) => {
    if (!onFeedback || saving) return;
    setSaving(true);
    try {
      await onFeedback(vote, note.trim() || undefined);
      setSavedVote(vote);
      setNote("");
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="ai-panel panel" aria-label="AI insights">
      <div className="panel-head">
        <div>
          <Eyebrow>
            AI INSIGHTS /{" "}
            {ai?.mode === "advisory"
              ? "ADVISORY MODE"
              : ai?.mode === "off"
                ? "DISABLED"
                : "SHADOW MODE"}
          </Eyebrow>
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
          {onFeedback && (
            <div className="ai-feedback-row">
              <span className="ai-muted">Was this score accurate?</span>
              <input
                type="text"
                className="ai-feedback-note"
                placeholder="Optional operator note..."
                value={note}
                onChange={(e) => setNote(e.target.value)}
                aria-label="Feedback note"
              />
              <div className="feedback-actions">
                <button
                  type="button"
                  className={`feedback-btn ${savedVote === "up" ? "active up" : ""}`}
                  aria-label="Confirm AI reading"
                  disabled={saving}
                  onClick={() => void handleVote("up")}
                >
                  <ThumbsUp size={14} /> Helpful
                </button>
                <button
                  type="button"
                  className={`feedback-btn ${savedVote === "down" ? "active down" : ""}`}
                  aria-label="Flag AI false alarm"
                  disabled={saving}
                  onClick={() => void handleVote("down")}
                >
                  <ThumbsDown size={14} /> False alarm
                </button>
              </div>
            </div>
          )}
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
