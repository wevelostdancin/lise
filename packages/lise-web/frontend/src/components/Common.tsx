import type { ReactNode } from 'react';

export function verdictWord(verdict: string): string {
  const value = verdict.toLowerCase();
  if (value.includes('refut') || value.includes('contrad')) return 'refutes';
  if (value.includes('support') || value.includes('confirm')) return 'supports';
  return 'neutral';
}

export function verdictClass(verdict: string): string {
  return verdictWord(verdict);
}

export function num(value: unknown): string {
  return typeof value === 'number' ? value.toLocaleString('en-US') : '—';
}

export function Skeleton({ rows = 3, label }: { rows?: number; label: string }) {
  return (
    <div className="skeleton" role="status" aria-label={label}>
      {Array.from({ length: rows }, (_, i) => <span key={i} className="skeleton-line" style={{ width: `${92 - i * 13}%` }} />)}
      <span className="sr-only">Loading {label}</span>
    </div>
  );
}

export function EmptyState({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <div className="empty-state">
      <p className="empty-title">{title}</p>
      <p className="empty-copy">{children}</p>
      {action}
    </div>
  );
}

export function ErrorState({ message, action }: { message: string; action?: ReactNode }) {
  return (
    <div className="error-state" role="alert">
      <p className="error-title">This view could not be loaded</p>
      <p>{message}</p>
      {action}
    </div>
  );
}

export function ShortSha({ value }: { value: string }) {
  return <code title={value}>{value.slice(0, 8)}…</code>;
}
