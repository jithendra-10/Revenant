import { Role } from '../../types';

export const ROLE_DUTIES: Record<Role, string> = {
  viewer: 'Can see everything, changes nothing',
  operator: 'Works on cases, cannot approve',
  approver: 'Approves or rejects, nothing else',
  admin: 'Manages accounts, cannot approve',
};

export const INPUT =
  'w-full bg-[#090D16] border border-slate-800 rounded-md px-2.5 py-1.5 text-xs text-slate-200 focus:outline-none focus:border-slate-600';
export const PRIMARY_BUTTON =
  'px-3 py-1.5 rounded-md bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold disabled:opacity-50';
export const QUIET_BUTTON =
  'px-3 py-1.5 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 text-xs font-semibold disabled:opacity-50';
