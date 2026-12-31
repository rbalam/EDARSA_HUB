import React, { useState } from "react";
import { ReviewRequestsPanel } from "./ReviewRequestsPanel";
import { EscalatedPanel } from "./EscalatedPanel";
import { R1Panel } from "./R1Panel";
import { ConvergencePanel } from "./ConvergencePanel";

export const GovernanceTab = () => {
  const [refreshKey, setRefreshKey] = useState(0);
  return (
    <div className="space-y-8" data-testid="wc-governance-tab">
      <ConvergencePanel />
      <ReviewRequestsPanel refreshKey={refreshKey} />
      <R1Panel />
      <EscalatedPanel onChanged={() => setRefreshKey((k) => k + 1)} />
    </div>
  );
};
