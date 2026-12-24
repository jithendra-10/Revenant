import React, { useState } from 'react';
import {
  Search,
  ShieldCheck,
  CheckCircle,
  Play,
  SlidersHorizontal,
  LogOut,
} from 'lucide-react';
import { DemoScenario, NavigationTab, ProviderName, SignedInUser } from '../../types';
import { demoMoney } from '../../services/apiClient';
import { formatLabel, formatMoney, PROVIDER_LABELS } from '../../lib/formatters';

interface TopBarProps {
  currentTab: NavigationTab;
  demoMode: boolean;
  searchQuery: string;
  onSearchChange: (q: string) => void;
  providers: ProviderName[];
  demoProvider: ProviderName;
  onDemoProviderChange: (provider: ProviderName) => void;
  onTriggerDemo: (scenario: DemoScenario) => void;
  onSimulateCapture: () => void;
  onTestIdempotency: () => void;
  user: SignedInUser;
  onSignOut: () => void;
}

const TITLES: Record<NavigationTab, string> = {
  LANDING: 'About',
  OVERVIEW: 'Overview',
  QUEUE: 'Cases',
  APPROVALS: 'Approvals',
  LEDGER: 'Ledger',
  ANALYTICS: 'Analytics',
  RECEIPTS: 'Decisions',
  AUDIT: 'Audit log',
  PIPELINES: 'Pipelines',
  MONITORING: 'Monitoring',
  SETTINGS: 'Settings',
};

export const TopBar: React.FC<TopBarProps> = ({
  currentTab,
  demoMode,
  searchQuery,
  onSearchChange,
  providers,
  demoProvider,
  onDemoProviderChange,
  onTriggerDemo,
  onSimulateCapture,
  onTestIdempotency,
  user,
  onSignOut,
}) => {
  const [showDemoMenu, setShowDemoMenu] = useState(false);
  const price = (scenario: DemoScenario) => {
    const { amount, currency } = demoMoney(demoProvider, scenario);
    return formatMoney(amount / 100, currency);
  };

  return (
    <header
      id="app-topbar"
      className="h-14 bg-[#090D16] border-b border-slate-800/90 px-5 flex items-center justify-between sticky top-0 z-20 select-none"
    >
      <span className="text-sm font-semibold text-white">{TITLES[currentTab]}</span>

      {/* Actions, search & demo controls */}
      <div className="flex items-center gap-2.5">
        {/* Global Search Bar */}
        <div className="relative w-56 lg:w-64">
          <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
          <input
            id="global-search-input"
            type="text"
            placeholder="Search case, reference or email"
            value={searchQuery}
            onChange={(e) => onSearchChange(e.target.value)}
            className="w-full bg-slate-900/90 border border-slate-800 text-slate-200 text-xs rounded-md pl-8 pr-8 py-1.5 focus:outline-none focus:border-slate-600 focus:ring-1 focus:ring-slate-600 transition placeholder:text-slate-500 font-sans"
          />
          {searchQuery ? (
            <button
              onClick={() => onSearchChange('')}
              className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-200 text-xs w-4 h-4 rounded flex items-center justify-center"
            >
              ×
            </button>
          ) : null}
        </div>

        {demoMode && (
        <div className="relative">
          <button
            id="btn-demo-menu"
            onClick={() => setShowDemoMenu(!showDemoMenu)}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-semibold border border-slate-700 shadow-sm transition active:scale-95 font-mono"
          >
            <SlidersHorizontal className="w-3.5 h-3.5 text-slate-400" />
            <span>Simulate event</span>
          </button>

          {showDemoMenu && (
            <div
              id="demo-dropdown-panel"
              className="absolute right-0 mt-2 w-72 bg-slate-900 border border-slate-700/90 rounded-lg shadow-xl p-2 z-50 space-y-1"
            >
              <div className="px-2 py-1 text-[10px] font-bold uppercase tracking-wider text-slate-400 flex items-center justify-between border-b border-slate-800 pb-1.5 mb-1 font-mono">
                <span>Create a test case</span>
                <span className="text-[9px] text-emerald-400 font-mono">DEMO</span>
              </div>

              <div role="group" aria-label="Payment provider" className="flex gap-1 px-1 pb-1">
                {providers.map((name) => (
                  <button
                    key={name}
                    id={`demo-provider-${name}`}
                    aria-pressed={name === demoProvider}
                    onClick={() => onDemoProviderChange(name)}
                    className={`flex-1 py-1 rounded text-[11px] font-semibold transition ${
                      name === demoProvider ? 'bg-slate-700 text-white' : 'text-slate-400 hover:bg-slate-800'
                    }`}
                  >
                    {PROVIDER_LABELS[name]}
                  </button>
                ))}
              </div>

              <button
                onClick={() => {
                  onTriggerDemo('PAYMENT_FAILURE');
                  setShowDemoMenu(false);
                }}
                className="w-full text-left px-2.5 py-1.5 rounded-md hover:bg-slate-800 text-xs text-slate-200 flex items-center justify-between group transition"
              >
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-rose-400" />
                  <div>
                    <div className="font-semibold text-slate-200 text-xs">1. Payment Failure ({price('PAYMENT_FAILURE')})</div>
                    <div className="text-[10px] text-slate-400">OTP not completed → Payment link</div>
                  </div>
                </div>
                <Play className="w-3 h-3 text-slate-400 group-hover:text-white" />
              </button>

              <button
                onClick={() => {
                  onTriggerDemo('CHECKOUT_ABANDONMENT');
                  setShowDemoMenu(false);
                }}
                className="w-full text-left px-2.5 py-1.5 rounded-md hover:bg-slate-800 text-xs text-slate-200 flex items-center justify-between group transition"
              >
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-amber-400" />
                  <div>
                    <div className="font-semibold text-slate-200 text-xs">2. Abandoned Cart ({price('CHECKOUT_ABANDONMENT')})</div>
                    <div className="text-[10px] text-slate-400">Order created, never paid</div>
                  </div>
                </div>
                <Play className="w-3 h-3 text-slate-400 group-hover:text-white" />
              </button>

              <button
                onClick={() => {
                  onTriggerDemo('MANDATE_FAILURE');
                  setShowDemoMenu(false);
                }}
                className="w-full text-left px-2.5 py-1.5 rounded-md hover:bg-slate-800 text-xs text-slate-200 flex items-center justify-between group transition"
              >
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-indigo-400" />
                  <div>
                    <div className="font-semibold text-slate-200 text-xs">3. Mandate Failure ({price('MANDATE_FAILURE')})</div>
                    <div className="text-[10px] text-slate-400">Low balance → Retry charge</div>
                  </div>
                </div>
                <Play className="w-3 h-3 text-slate-400 group-hover:text-white" />
              </button>

              <button
                onClick={() => {
                  onTriggerDemo('HIGH_VALUE');
                  setShowDemoMenu(false);
                }}
                className="w-full text-left px-2.5 py-1.5 rounded-md hover:bg-slate-800 text-xs text-slate-200 flex items-center justify-between group transition"
              >
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-amber-400" />
                  <div>
                    <div className="font-semibold text-slate-200 text-xs">4. High-Value Case ({price('HIGH_VALUE')})</div>
                    <div className="text-[10px] text-slate-400">Above the limit → Approval</div>
                  </div>
                </div>
                <Play className="w-3 h-3 text-slate-400 group-hover:text-white" />
              </button>

              <button
                id="btn-demo-card-testing"
                onClick={() => {
                  onTriggerDemo('CARD_TESTING');
                  setShowDemoMenu(false);
                }}
                className="w-full text-left px-2.5 py-1.5 rounded-md hover:bg-slate-800 text-xs text-slate-200 flex items-center justify-between group transition"
              >
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-rose-400" />
                  <div>
                    <div className="font-semibold text-slate-200 text-xs">5. Card Testing (10 × {price('CARD_TESTING')})</div>
                    <div className="text-[10px] text-slate-400">Ten cards, one customer → Blocked</div>
                  </div>
                </div>
                <Play className="w-3 h-3 text-slate-400 group-hover:text-white" />
              </button>

              <div className="border-t border-slate-800 pt-1 mt-1 space-y-0.5">
                <button
                  onClick={() => {
                    onTestIdempotency();
                    setShowDemoMenu(false);
                  }}
                  className="w-full text-left px-2.5 py-1.5 rounded-md hover:bg-slate-800 text-xs text-slate-300 flex items-center justify-between transition"
                >
                  <span className="flex items-center gap-1.5">
                    <ShieldCheck className="w-3.5 h-3.5 text-indigo-400" />
                    <span>Send the same event twice</span>
                  </span>
                  <span className="text-[10px] font-mono text-slate-400">Ignored</span>
                </button>

                <button
                  onClick={() => {
                    onSimulateCapture();
                    setShowDemoMenu(false);
                  }}
                  className="w-full text-left px-2.5 py-1.5 rounded-md hover:bg-slate-800 text-xs text-slate-300 flex items-center justify-between transition"
                >
                  <span className="flex items-center gap-1.5">
                    <CheckCircle className="w-3.5 h-3.5 text-emerald-400" />
                    <span>Customer pays a waiting case</span>
                  </span>
                  <span className="text-[10px] font-mono text-emerald-400">Webhook</span>
                </button>
              </div>
            </div>
          )}
        </div>
        )}

        <div className="flex items-center gap-2 pl-2.5 border-l border-slate-800">
          <div id="signed-in-user" className="text-right leading-tight">
            <div className="text-xs font-semibold text-slate-200">{user.username}</div>
            <div className="text-[10px] text-slate-400">{formatLabel(user.role)}</div>
          </div>
          <button
            id="btn-sign-out"
            onClick={onSignOut}
            aria-label="Sign out"
            title="Sign out"
            className="p-1.5 rounded-md text-slate-400 hover:text-slate-200 hover:bg-slate-800"
          >
            <LogOut className="w-4 h-4" />
          </button>
        </div>
      </div>
    </header>
  );
};

