import React, { useState } from 'react';
import { Role, SignedInUser } from '../../types';
import { apiClient } from '../../services/apiClient';
import { formatLabel } from '../../lib/formatters';
import { INPUT, PRIMARY_BUTTON, ROLE_DUTIES } from '../common/accounts';

interface SignInScreenProps {
  demoMode: boolean;
  onSignedIn: (user: SignedInUser) => void;
}

export const SignInScreen: React.FC<SignInScreenProps> = ({ demoMode, onSignedIn }) => {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const signIn = async (attempt: () => Promise<SignedInUser>) => {
    setBusy(true);
    setError(null);
    try {
      onSignedIn(await attempt());
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong.');
      setPassword('');
      setBusy(false);
    }
  };

  return (
    <main id="sign-in-screen" className="flex-1 flex items-center justify-center p-4">
      <div className="w-full max-w-sm rounded-lg border border-slate-800 bg-[#0E131F] p-6 space-y-5 text-xs">
        <h1 className="text-lg font-bold text-white">Sign in to Revenant</h1>

        {demoMode && (
          <section className="space-y-2">
            <p className="text-slate-300">This is a demo with simulated payments. Choose a role to try:</p>
            {(Object.keys(ROLE_DUTIES) as Role[]).map((role) => (
              <button
                key={role}
                id={`demo-sign-in-${role}`}
                disabled={busy}
                onClick={() => signIn(() => apiClient.signInToDemo(role))}
                className="w-full p-2.5 rounded-md border border-slate-700 bg-slate-800/60 hover:bg-slate-700 text-left disabled:opacity-50"
              >
                <span className="block font-semibold text-white">{formatLabel(role)}</span>
                <span className="block text-[11px] text-slate-400">{ROLE_DUTIES[role]}</span>
              </button>
            ))}
            <p className="pt-3 border-t border-slate-800 text-slate-400">Or use an account:</p>
          </section>
        )}

        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            signIn(() => apiClient.signIn(username, password));
          }}
        >
          <label className="block space-y-1">
            <span className="text-slate-300">Username</span>
            <input id="sign-in-username" autoComplete="username" required value={username} onChange={(e) => setUsername(e.target.value)} className={INPUT} />
          </label>
          <label className="block space-y-1">
            <span className="text-slate-300">Password</span>
            <input id="sign-in-password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} className={INPUT} />
          </label>
          {error && <p role="alert" className="text-rose-300">{error}</p>}
          <button id="btn-sign-in" type="submit" disabled={busy} className={`w-full ${PRIMARY_BUTTON}`}>Sign in</button>
        </form>
      </div>
    </main>
  );
};
