/** Formatting helpers. Every one of them shows a missing value as "—". */

const MISSING = '—';

export function formatINR(rupees: number | null | undefined): string {
  if (rupees == null) return MISSING;
  if (Math.abs(rupees) >= 100000) return `₹${(rupees / 100000).toFixed(2).replace(/\.00$/, '')}L`;
  return new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(rupees);
}

/** An amount in its own currency. */
export function formatMoney(amount: number | null | undefined, currency: string): string {
  if (currency === 'INR') return formatINR(amount);
  return amount == null ? MISSING : new Intl.NumberFormat('en-US', { style: 'currency', currency }).format(amount);
}

/** Takes a fraction: 0.564 -> "56.4%". */
export function formatPercent(fraction: number | null | undefined, digits = 1): string {
  return fraction == null ? MISSING : `${(fraction * 100).toFixed(digits)}%`;
}

/** CUSTOMER_AUTH_FAILURE -> "Customer auth failure" */
export function formatLabel(code: string | null | undefined): string {
  if (!code) return MISSING;
  const text = code.replace(/_/g, ' ').toLowerCase();
  return text[0].toUpperCase() + text.slice(1);
}

export function formatRelativeTime(isoString: string): string {
  const diffSec = Math.floor((Date.now() - new Date(isoString).getTime()) / 1000);
  if (diffSec < 60) return 'just now';
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return `${Math.floor(diffSec / 86400)}d ago`;
}

export function formatDateTime(isoString: string): string {
  return (
    new Intl.DateTimeFormat('en-IN', {
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: true,
      timeZone: 'Asia/Kolkata',
    }).format(new Date(isoString)) + ' IST'
  );
}

export function downloadFile(name: string, content: string, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

export function toCSV(rows: Array<Array<string | number | null>>): string {
  return rows
    .map((row) =>
      row
        .map((v) => {
          const text = String(v ?? '');
          // A leading = + - @ would run as a formula when opened in Excel.
          const safe = typeof v === 'string' && /^[=+\-@]/.test(text) ? `'${text}` : text;
          return `"${safe.replace(/"/g, '""')}"`;
        })
        .join(','),
    )
    .join('\n');
}

export const PROVIDER_LABELS: Record<string, string> = {
  razorpay: 'Razorpay',
  stripe: 'Stripe',
  paypal: 'PayPal',
};

export const PIPELINE_LABELS: Record<string, string> = {
  PAYMENT_FAILURE: 'Payment failure',
  CHECKOUT_ABANDONMENT: 'Checkout abandonment',
  MANDATE_FAILURE: 'Mandate failure',
};

export function getPipelineColor(pipeline: string) {
  const label = PIPELINE_LABELS[pipeline] ?? pipeline;
  switch (pipeline) {
    case 'PAYMENT_FAILURE':
      return { badge: 'bg-rose-950/50 text-rose-300 border-rose-800/80', dot: 'bg-rose-400', label };
    case 'CHECKOUT_ABANDONMENT':
      return { badge: 'bg-amber-950/50 text-amber-300 border-amber-800/80', dot: 'bg-amber-400', label };
    case 'MANDATE_FAILURE':
      return { badge: 'bg-indigo-950/50 text-indigo-300 border-indigo-800/80', dot: 'bg-indigo-400', label };
    default:
      return { badge: 'bg-slate-900 text-slate-300 border-slate-800', dot: 'bg-slate-400', label };
  }
}

const GREEN = { bg: 'bg-emerald-950/50 text-emerald-300 border-emerald-800/80', dot: 'bg-emerald-400' };
const AMBER = { bg: 'bg-amber-950/50 text-amber-300 border-amber-800/80', dot: 'bg-amber-400' };
const INDIGO = { bg: 'bg-indigo-950/50 text-indigo-300 border-indigo-800/80', dot: 'bg-indigo-400' };
const GREY = { bg: 'bg-slate-900 text-slate-300 border-slate-700', dot: 'bg-slate-400' };

export function getStatusBadge(status: string) {
  const label = formatLabel(status);
  switch (status) {
    case 'RECOVERED':
    case 'MANDATE_RECOVERED':
      return { ...GREEN, label };
    case 'APPROVAL_REQUIRED':
      return { ...AMBER, label };
    case 'ESCALATED':
      return { ...AMBER, label: 'Sent to a person' };
    case 'ACTION_PROPOSED':
    case 'ACTION_APPROVED':
    case 'ACTION_EXECUTED':
    case 'PAYMENT_PENDING':
      return { ...INDIGO, label };
    case 'ABANDONED_UNRECOVERED':
      return { ...GREY, label: 'Not recovered' };
    default:
      return { ...GREY, label };
  }
}
