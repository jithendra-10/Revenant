import React, { useCallback, useEffect, useState } from 'react';
import { Account, Role, SignedInUser } from '../../types';
import { apiClient } from '../../services/apiClient';
import { formatLabel } from '../../lib/formatters';
import { INPUT, PRIMARY_BUTTON, QUIET_BUTTON, ROLE_DUTIES } from '../common/accounts';

const PANEL = 'rounded-lg border border-slate-800 bg-[#0E131F] p-4 space-y-3 text-xs';
const ROLES = Object.keys(ROLE_DUTIES) as Role[];

const RoleSelect: React.FC<{ label: string; value: Role; disabled?: boolean; onChange: (role: Role) => void }> = ({ label, value, disabled, onChange }) => (
  <select
    aria-label={label}
    value={value}
    disabled={disabled}
    onChange={(e) => onChange(e.target.value as Role)}
    className="bg-[#090D16] border border-slate-800 rounded-md px-2.5 py-1.5 text-slate-200 disabled:opacity-60"
  >
    {ROLES.map((role) => (
      <option key={role} value={role}>{formatLabel(role)}</option>
    ))}
  </select>
);

/** Runs a change and keeps its result as a message below the form. */
const useMessage = () => {
  const [message, setMessage] = useState<{ text: string; isError: boolean } | null>(null);
  const attempt = async (action: () => Promise<string>) => {
    try {
      setMessage({ text: await action(), isError: false });
      return true;
    } catch (err) {
      setMessage({ text: err instanceof Error ? err.message : 'Something went wrong.', isError: true });
      return false;
    }
  };
  const view = message && (
    <p role="status" className={message.isError ? 'text-rose-300' : 'text-emerald-300'}>{message.text}</p>
  );
  return { attempt, view };
};

export const OwnPasswordPanel: React.FC = () => {
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const { attempt, view } = useMessage();
  return (
    <form
      id="own-password-panel"
      className={PANEL}
      onSubmit={async (e) => {
        e.preventDefault();
        const changed = await attempt(async () => {
          await apiClient.changePassword(current, next);
          return 'Password changed. You are signed out on other devices.';
        });
        setCurrent('');
        if (changed) setNext('');
      }}
    >
      <h2 className="text-sm font-bold text-white">Your password</h2>
      <div className="flex flex-wrap items-end gap-3">
        <label className="space-y-1">
          <span className="text-slate-300">Current password</span>
          <input type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} className={INPUT} />
        </label>
        <label className="space-y-1">
          <span className="text-slate-300">New password (12 or more characters)</span>
          <input type="password" autoComplete="new-password" required minLength={12} value={next} onChange={(e) => setNext(e.target.value)} className={INPUT} />
        </label>
        <button type="submit" className={PRIMARY_BUTTON}>Change password</button>
      </div>
      {view}
    </form>
  );
};

export const AccountsPanel: React.FC<{ user: SignedInUser }> = ({ user }) => {
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [username, setUsername] = useState('');
  const [role, setRole] = useState<Role>('viewer');
  const [password, setPassword] = useState('');
  const { attempt, view } = useMessage();

  const load = useCallback(async () => setAccounts(await apiClient.getAccounts()), []);
  useEffect(() => {
    attempt(async () => {
      await load();
      return '';
    });
  }, [load]);

  const change = (account: Account, what: { role?: Role; is_active?: boolean }) =>
    attempt(async () => {
      await apiClient.changeAccount(account.id, what);
      await load();
      return `Changed ${account.username}. They have to sign in again.`;
    });

  return (
    <section id="accounts-panel" className={PANEL}>
      <h2 className="text-sm font-bold text-white">Accounts</h2>
      <ul className="divide-y divide-slate-800/80">
        {accounts.map((account) => {
          const isLocked = account.username === user.username || (user.demo && !account.demo);
          return (
            <li key={account.id} className="py-2 flex flex-wrap items-center justify-between gap-3">
              <span className={account.is_active ? 'text-slate-200' : 'text-slate-500 line-through'}>
                {account.username}
                {account.username === user.username && ' (you)'}
              </span>
              <span className="flex items-center gap-2">
                <RoleSelect
                  label={`Role of ${account.username}`}
                  value={account.role}
                  disabled={isLocked}
                  onChange={(next) => change(account, { role: next })}
                />
                <button disabled={isLocked} onClick={() => change(account, { is_active: !account.is_active })} className={QUIET_BUTTON}>
                  {account.is_active ? 'Switch off' : 'Switch on'}
                </button>
              </span>
            </li>
          );
        })}
      </ul>
      <form
        className="flex flex-wrap items-end gap-3 pt-3 border-t border-slate-800"
        onSubmit={async (e) => {
          e.preventDefault();
          const created = await attempt(async () => {
            await apiClient.createAccount(username, role, password);
            await load();
            return `Created ${username}.`;
          });
          setPassword('');
          if (created) setUsername('');
        }}
      >
        <label className="space-y-1">
          <span className="text-slate-300">New username</span>
          <input id="new-username" autoComplete="off" required value={username} onChange={(e) => setUsername(e.target.value)} className={INPUT} />
        </label>
        <label className="space-y-1">
          <span className="text-slate-300">First password (12 or more characters)</span>
          <input id="new-password" type="password" autoComplete="new-password" required minLength={12} value={password} onChange={(e) => setPassword(e.target.value)} className={INPUT} />
        </label>
        <RoleSelect label="Role of the new account" value={role} onChange={setRole} />
        <button id="btn-create-account" type="submit" className={PRIMARY_BUTTON}>Create account</button>
      </form>
      <p className="text-slate-400">{formatLabel(role)}: {ROLE_DUTIES[role]}.</p>
      {view}
    </section>
  );
};
