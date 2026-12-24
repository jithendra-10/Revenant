import React from 'react';
import {
  Activity,
  LayoutDashboard,
  ListOrdered,
  ShieldAlert,
  BookOpenCheck,
  BarChart3,
  FileText,
  History,
  GitFork,
  Settings,
  Sliders,
} from 'lucide-react';
import { NavigationTab } from '../../types';

export type NavTab = NavigationTab;

interface SidebarProps {
  currentTab: NavigationTab | string;
  onSelectTab: (tab: NavigationTab) => void;
  demoMode: boolean;
  pendingApprovalsCount: number;
  openCasesCount: number;
}

export const Sidebar: React.FC<SidebarProps> = ({
  currentTab,
  onSelectTab,
  demoMode,
  pendingApprovalsCount,
  openCasesCount,
}) => {
  const normalizedCurrentTab = (currentTab || 'OVERVIEW').toUpperCase();

  const operationsNav = [
    {
      id: 'OVERVIEW' as NavigationTab,
      label: 'Overview',
      icon: LayoutDashboard,
      badge: null,
    },
    {
      id: 'QUEUE' as NavigationTab,
      label: 'Recovery',
      icon: ListOrdered,
      badge: openCasesCount > 0 ? `${openCasesCount}` : null,
      badgeColor: 'bg-slate-800 text-slate-300 border-slate-700',
    },
    {
      id: 'APPROVALS' as NavigationTab,
      label: 'Approvals',
      icon: ShieldAlert,
      badge: pendingApprovalsCount > 0 ? `${pendingApprovalsCount}` : null,
      badgeColor: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
    },
    {
      id: 'LEDGER' as NavigationTab,
      label: 'Ledger',
      icon: BookOpenCheck,
      badge: null,
    },
    {
      id: 'ANALYTICS' as NavigationTab,
      label: 'Analytics',
      icon: BarChart3,
      badge: null,
    },
    {
      id: 'RECEIPTS' as NavigationTab,
      label: 'Decisions',
      icon: FileText,
      badge: null,
    },
    {
      id: 'AUDIT' as NavigationTab,
      label: 'Audit',
      icon: History,
      badge: null,
    },
    {
      id: 'PIPELINES' as NavigationTab,
      label: 'Pipelines',
      icon: GitFork,
      badge: null,
    },
    {
      id: 'MONITORING' as NavigationTab,
      label: 'Monitoring',
      icon: Activity,
      badge: null,
    },
  ];

  const configNav = [
    {
      id: 'SETTINGS' as NavigationTab,
      label: 'Settings',
      icon: Settings,
      badge: null,
    },
    {
      id: 'LANDING' as NavigationTab,
      label: 'Product Info',
      icon: Sliders,
      badge: null,
    },
  ];

  const renderNavGroup = (title: string, items: typeof operationsNav) => (
    <div className="space-y-0.5">
      {title && (
        <div className="px-3 py-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500 font-mono">
          {title}
        </div>
      )}
      {items.map((item) => {
        const Icon = item.icon;
        const isActive = normalizedCurrentTab === item.id;

        return (
          <button
            key={item.id}
            id={`nav-item-${item.id}`}
            onClick={() => onSelectTab(item.id)}
            className={`w-full flex items-center justify-between px-3 py-1.5 rounded-md text-xs font-medium transition-colors ${
              isActive
                ? 'bg-slate-800 text-white font-semibold shadow-xs'
                : 'text-slate-400 hover:text-slate-200 hover:bg-slate-800/40'
            }`}
          >
            <div className="flex items-center gap-2.5">
              <Icon className={`w-4 h-4 ${isActive ? 'text-indigo-400' : 'text-slate-500'}`} />
              <span>{item.label}</span>
            </div>

            {item.badge && (
              <span
                className={`text-[10px] font-mono font-medium px-1.5 py-0.2 rounded border ${
                  isActive ? 'bg-slate-700 text-white border-slate-600' : item.badgeColor
                }`}
              >
                {item.badge}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );

  return (
    <aside
      id="app-sidebar"
      className="w-60 bg-[#090D16] border-r border-slate-800/90 flex flex-col justify-between shrink-0 h-screen sticky top-0 select-none z-20"
    >
      {/* Brand logo & status */}
      <div>
        <div className="p-4 border-b border-slate-800/90">
          <div className="flex items-center gap-2.5">
            <div className="w-7 h-7 rounded-md bg-indigo-600 flex items-center justify-center text-white shrink-0 shadow-xs font-bold text-xs font-mono">
              R
            </div>
            <div>
              <div className="flex items-center gap-1.5">
                <span className="font-bold text-sm tracking-tight text-white">REVENANT</span>
              </div>
              <p className="text-[10px] text-slate-400 font-mono">Revenue Operations</p>
            </div>
          </div>

          {demoMode && (
            <div className="mt-3 px-2.5 py-1 rounded bg-slate-900/90 border border-slate-800 text-[10px] text-slate-300">
              Demo mode: simulated payments
            </div>
          )}
        </div>

        {/* Categorized Navigation */}
        <nav className="p-2.5 space-y-3">
          {renderNavGroup('', operationsNav)}
          <div className="my-2 border-t border-slate-800/80 mx-2" />
          {renderNavGroup('Configuration', configNav)}
        </nav>
      </div>

    </aside>
  );
};


