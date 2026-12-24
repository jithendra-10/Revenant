import React from 'react';
import { EvaluationMetrics, NavigationTab, PolicySettings } from '../../types';
import { formatINR, formatPercent } from '../../lib/formatters';
import { ArrowRight, ShieldCheck } from 'lucide-react';

interface ProductLandingScreenProps {
  evaluation: EvaluationMetrics;
  settings: PolicySettings;
  onNavigateToTab: (tab: NavigationTab) => void;
}

const PANEL = 'p-5 rounded-lg bg-[#0E131F] border border-slate-800';

export const ProductLandingScreen: React.FC<ProductLandingScreenProps> = ({ evaluation, settings, onNavigateToTab }) => {
  const find = (policy: string) => evaluation.strategies.find((s) => s.policy === policy);
  const revenant = find('revenant_hybrid');
  const contactAll = find('contact_all');

  const steps: Array<[string, string]> = [
    ['Detect', 'A signed webhook or an order scan opens a case. Repeated events are ignored.'],
    ['Diagnose', 'Fixed formulas score how likely the payment is to recover, and rules find the cause.'],
    ['Decide', 'The action with the best expected value is chosen from a fixed list.'],
    ['Check', 'The safety gate can block it or send it to a person.'],
    ['Confirm', 'A case counts as recovered only after a confirmed payment.'],
  ];

  const rules = [
    'The case is still open for action',
    'The payment is not already captured',
    'No dispute, and the customer has not opted out',
    'No high fraud risk; a medium risk needs human approval',
    `At most ${settings.max_contacts_per_case} contacts per case`,
    `No messages from ${settings.quiet_hours_start} to ${settings.quiet_hours_end}, customer's local time`,
    'Only one active payment link',
    'The amount is not more than what is owed',
    `At most ${settings.max_case_attempts} attempts, within ${settings.case_max_age_hours} hours`,
    `A recovery score of at least ${formatPercent(settings.trained_abstain_threshold, 0)} for failed payments, ${formatPercent(settings.confidence_abstain_threshold, 0)} for checkouts and subscriptions`,
    `Amounts above ${formatINR(settings.approval_threshold_inr)} need human approval`,
  ];

  return (
    <div id="product-landing-screen" className="space-y-6 max-w-5xl">
      <section className={`${PANEL} sm:p-8 space-y-4`}>
        <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-white">Recover failed payments, safely</h1>
        <p className="text-sm text-slate-300 leading-relaxed max-w-2xl">
          Revenant follows up on failed payments, abandoned checkouts and failed subscription charges. AI explains, rules
          decide, and people approve large amounts.
        </p>
        <button
          id="hero-btn-launch-console"
          onClick={() => onNavigateToTab('OVERVIEW')}
          className="flex items-center gap-2 px-4 py-2 rounded-md bg-indigo-600 hover:bg-indigo-500 text-white font-semibold text-xs"
        >
          Open overview
          <ArrowRight className="w-3.5 h-3.5" />
        </button>
      </section>

      <section className={PANEL}>
        <h2 className="text-sm font-semibold text-white">How it works</h2>
        <ol className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-4 mt-3">
          {steps.map(([title, text], i) => (
            <li key={title} className="text-xs">
              <span className="text-indigo-300 font-semibold">{i + 1}. {title}</span>
              <p className="text-slate-400 mt-1 leading-relaxed">{text}</p>
            </li>
          ))}
        </ol>
      </section>

      <section className={PANEL}>
        <h2 className="text-sm font-semibold text-white">Safety rules</h2>
        <ul className="grid grid-cols-1 sm:grid-cols-2 gap-2 mt-3">
          {rules.map((rule) => (
            <li key={rule} className="flex items-center gap-2 text-xs text-slate-300">
              <ShieldCheck className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
              {rule}
            </li>
          ))}
        </ul>
      </section>

      {revenant && contactAll && (
        <section className={PANEL}>
          <h2 className="text-sm font-semibold text-white">Simulation result</h2>
          <p className="text-xs text-slate-300 mt-2 leading-relaxed">
            On {evaluation.cases} synthetic payment failures, Revenant recovered {formatPercent(revenant.recovery_rate)} with{' '}
            {revenant.contacts} contacts and {revenant.safety_violations} safety violations. Contacting everyone recovered{' '}
            {formatPercent(contactAll.recovery_rate)} with {contactAll.contacts} contacts and {contactAll.safety_violations}{' '}
            violations. These are assumed recovery rates, not real customers.
          </p>
          <button onClick={() => onNavigateToTab('ANALYTICS')} className="text-xs text-indigo-400 hover:text-indigo-300 mt-3">
            See the full comparison
          </button>
        </section>
      )}
    </div>
  );
};
