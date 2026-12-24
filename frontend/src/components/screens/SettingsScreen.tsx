import React from 'react';
import { PolicySettings, SignedInUser } from '../../types';
import { formatINR, formatPercent, PROVIDER_LABELS } from '../../lib/formatters';
import { AccountsPanel, OwnPasswordPanel } from './AccountsPanel';
import { Lock } from 'lucide-react';

interface SettingsScreenProps {
  settings: PolicySettings;
  user: SignedInUser;
}

export const SettingsScreen: React.FC<SettingsScreenProps> = ({ settings, user }) => {
  const rows: Array<[string, string, string]> = [
    ['Human approval above', formatINR(settings.approval_threshold_inr), 'APPROVAL_THRESHOLD_INR'],
    ['Lowest score to act on: failed payments', formatPercent(settings.trained_abstain_threshold, 0), 'TRAINED_ABSTAIN_THRESHOLD'],
    ['Lowest score to act on: checkouts, subscriptions', formatPercent(settings.confidence_abstain_threshold, 0), 'CONFIDENCE_ABSTAIN_THRESHOLD'],
    ['Score shown as high confidence', formatPercent(settings.confidence_auto_threshold, 0), 'CONFIDENCE_AUTO_THRESHOLD'],
    ['Contacts per case', String(settings.max_contacts_per_case), 'MAX_CONTACTS_PER_CASE'],
    ['Attempts per case', String(settings.max_case_attempts), 'MAX_CASE_ATTEMPTS'],
    ['Oldest case to act on', `${settings.case_max_age_hours} hours`, 'CASE_MAX_AGE_HOURS'],
    ['No messages between', `${settings.quiet_hours_start} and ${settings.quiet_hours_end}, customer's local time`, 'QUIET_HOURS_START, QUIET_HOURS_END'],
    ['Payment link expires after', `${settings.default_link_expiry_hours} hours`, 'DEFAULT_LINK_EXPIRY_HOURS'],
    ['Local time if the customer\'s country is not known', settings.default_timezone, 'DEFAULT_TIMEZONE'],
    ['Contacts per customer in 24 hours', String(settings.max_contacts_per_customer_24h), 'MAX_CONTACTS_PER_CUSTOMER_24H'],
    ['Pause between two messages to one customer', `${settings.contact_cooldown_minutes} minutes`, 'CONTACT_COOLDOWN_MINUTES'],
    [
      'Payment providers',
      `${settings.providers.map((p) => PROVIDER_LABELS[p]).join(', ') || 'None'}${settings.demo_mode ? ' (simulated)' : ''}`,
      'DEMO_MODE and provider keys',
    ],
    [
      'Rupee rates for the approval limit',
      Object.entries(settings.inr_rates).map(([currency, rate]) => `${currency} ${rate}`).join(', '),
      'INR_RATES',
    ],
  ];

  return (
    <div id="settings-screen" className="space-y-6 max-w-4xl">
      <div className="pb-3 border-b border-slate-800/80">
        <h1 className="text-xl font-bold text-white tracking-tight">Settings</h1>
        <p className="text-xs text-slate-400 mt-0.5">The limits the safety gate uses right now.</p>
      </div>

      <p className="flex items-center gap-2 p-3 rounded-md bg-[#0E131F] border border-slate-800 text-xs text-slate-300">
        <Lock className="w-3.5 h-3.5 text-slate-400 shrink-0" />
        Read-only. To change a value, set its variable in the backend's .env file and restart it.
      </p>

      <div className="rounded-lg border border-slate-800 bg-[#0E131F] overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="bg-[#090D16] text-slate-400 uppercase border-b border-slate-800 text-[10px] font-mono">
            <tr>
              <th className="py-2.5 px-4">Rule</th>
              <th className="py-2.5 px-4">Value</th>
              <th className="py-2.5 px-4">Variable</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/80">
            {rows.map(([label, value, variable]) => (
              <tr key={variable}>
                <td className="py-2.5 px-4 text-slate-300">{label}</td>
                <td className="py-2.5 px-4 text-white font-semibold font-mono">{value}</td>
                <td className="py-2.5 px-4 text-slate-500 font-mono text-[11px]">{variable}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {user.permissions.includes('manage_users') && <AccountsPanel user={user} />}
      {!user.demo && <OwnPasswordPanel />}
    </div>
  );
};
