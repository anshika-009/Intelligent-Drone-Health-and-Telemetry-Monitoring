import { Filter } from "lucide-react";
import { useEffect, useState } from "react";
import { useAuth } from "@clerk/react";
import { AiAdvisoryNotice } from "../../components/AiInsightsPanel";
import { AlertRow, Metric, SectionHeading } from "../../components/common";
import { useApp } from "../../store/AppStore";
import { aiService, telemetryService } from "../../services/api";
import type { FeedbackVote } from "../../types";

export function AlertsPage() {
  const [alerts, setAlerts] = useState<any[]>([]);
  const [votes, setVotes] = useState<Record<string, FeedbackVote>>({});
  const { acknowledgeAlert, ai } = useApp();
  const { getToken } = useAuth();

  const submitAlertFeedback = async (
    alertId: string,
    timestamp: string,
    vote: FeedbackVote,
  ) => {
    setVotes((prev) => ({ ...prev, [alertId]: vote }));
    try {
      const token = await getToken();
      await aiService.submitFeedback(token, {
        target_type: "alert",
        alert_id: alertId,
        target_ts: timestamp,
        vote,
      });
    } catch {
      // keep UI responsive when offline
    }
  };

  const handleAcknowledge = (alertId: string) => {
    acknowledgeAlert(alertId);
    setAlerts((prev) =>
      prev.map((a) => (a.id === alertId ? { ...a, acknowledged: true } : a)),
    );
  };

  useEffect(() => {
    let mounted = true;
    const loadAlerts = async () => {
      const token = await getToken();
      const data = await telemetryService.alerts(token);
      if (mounted) setAlerts(data as any[]);
    };
    void loadAlerts();
    return () => {
      mounted = false;
    };
  }, [getToken]);

  return (
    <div className="page">
      <SectionHeading
        eyebrow="RULE ENGINE / EXPLAINABLE"
        title="Alerts & recommendations"
        copy="Every signal includes its source, current value, and a recommended next action."
        action={
          <button className="button ghost">
            <Filter size={15} /> Filter
          </button>
        }
      />
      <div className="alert-summary">
        <Metric
          label="Active signals"
          value={alerts.filter((a) => !a.acknowledged).length}
        />
        <Metric
          label="Warnings"
          value={
            alerts.filter((a) => a.severity === "WARNING" && !a.acknowledged)
              .length
          }
          tone="warning"
        />
        <Metric
          label="Critical"
          value={
            alerts.filter((a) => a.severity === "CRITICAL" && !a.acknowledged)
              .length
          }
          tone="critical"
        />
        <Metric
          label="Acknowledged"
          value={alerts.filter((a) => a.acknowledged).length}
        />
      </div>
      <AiAdvisoryNotice ai={ai} />
      <div className="alert-list">
        {alerts.map((a) => (
          <AlertRow
            key={a.id}
            {...a}
            feedbackVote={votes[a.id] ?? null}
            onFeedback={(vote) => void submitAlertFeedback(a.id, a.timestamp, vote)}
            onAcknowledge={() => handleAcknowledge(a.id)}
          />
        ))}
      </div>
    </div>
  );
}
