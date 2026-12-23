import React from 'react';
import { ShieldAlert } from 'lucide-react';
import { RecoveryCase } from '../../types';

/** Why the fraud check stopped a case. Shows nothing when it found no risk. */
export const FraudReasons: React.FC<{ caseData: RecoveryCase }> = ({ caseData }) => {
  if (caseData.fraud_reasons.length === 0) return null;
  const isHigh = caseData.fraud_level === 'HIGH';
  return (
    <div
      id="fraud-reasons"
      className={`p-3 rounded-md border text-xs ${
        isHigh ? 'bg-rose-950/30 border-rose-800/80 text-rose-200' : 'bg-amber-950/30 border-amber-800/80 text-amber-200'
      }`}
    >
      <h3 className="font-semibold flex items-center gap-1.5">
        <ShieldAlert className="w-4 h-4 shrink-0" />
        {isHigh ? 'High fraud risk: recovery is blocked' : 'Medium fraud risk: a person must check it'}
      </h3>
      <ul className="list-disc pl-9 mt-1.5 space-y-0.5">
        {caseData.fraud_reasons.map((reason) => (
          <li key={reason.code}>{reason.detail}</li>
        ))}
      </ul>
    </div>
  );
};
