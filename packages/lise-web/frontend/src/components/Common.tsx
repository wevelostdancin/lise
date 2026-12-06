import type { ReactNode } from 'react';
import { currentLang, pluralOf, t, type Key } from '../i18n';

const verdictKeys: Record<string, Key> = {
  contradiction: 'verdict.contradiction',
  conditional_divergence: 'verdict.conditional_divergence',
  wrong: 'feedback.verdict.wrong',
  quote_mismatch: 'feedback.verdict.quote_mismatch',
  ok: 'feedback.verdict.ok',
};

export function verdictWord(verdict: string): string {
  const key = verdictKeys[verdict];
  return key ? t(key) : verdict;
}

export function verdictClass(verdict: string): string {
  if (verdict === 'contradiction') return 'refutes';
  if (verdict === 'conditional_divergence') return 'neutral';
  return 'neutral';
}

const flagKeys: Record<string, Key> = {
  ortholog_site_mismatch: 'flag.ortholog_site_mismatch',
  ortholog_domain_divergence: 'flag.ortholog_domain_divergence',
  off_target_activity: 'flag.off_target_activity',
  unreachable_localization: 'flag.unreachable_localization',
  low_structure_confidence: 'flag.low_structure_confidence',
  no_experimental_structure: 'flag.no_experimental_structure',
  ortholog_missing: 'flag.ortholog_missing',
  dosage_not_comparable: 'flag.dosage_not_comparable',
};

export function flagTitle(kind: string): string {
  const key = flagKeys[kind];
  return key ? t(key) : kind;
}

const axisKeys: Record<string, Key> = {
  dosage: 'axis.dosage', timepoint: 'axis.timepoint', population: 'axis.population',
  study_type: 'axis.study_type', outcome: 'axis.outcome', system: 'axis.system',
};

export function axisLabel(axis: string): string {
  const key = axisKeys[axis];
  return key ? t(key) : axis;
}

const runStatusKeys: Record<string, Key> = {
  running: 'status.running',
  completed: 'status.completed',
  failed: 'status.failed',
  cancelled: 'status.cancelled',
};

export function runStatusLabel(status: string): string {
  const key = runStatusKeys[status];
  return key ? t(key) : status;
}

export function plural(value: number, forms: [string, string, string]): string {
  return pluralOf(currentLang(), value, forms);
}

export function num(value: unknown): string {
  return typeof value === 'number' ? value.toLocaleString(currentLang() === 'ru' ? 'ru-RU' : 'en-US') : '—';
}

export function Skeleton({ rows = 3, label }: { rows?: number; label: string }) {
  return (
    <div className="skeleton" role="status" aria-label={label}>
      {Array.from({ length: rows }, (_, i) => <span key={i} className="skeleton-line" style={{ width: String(92 - i * 13) + '%' }} />)}
      <span className="sr-only">{t('common.loading', { label })}</span>
    </div>
  );
}

export function EmptyState({ title, action, children, testId }: { title: string; action?: ReactNode; children: ReactNode; testId?: string }) {
  return (
    <div className="empty-state" data-testid={testId}>
      <p className="empty-title">{title}</p>
      <p className="empty-copy">{children}</p>
      {action}
    </div>
  );
}

export function ErrorState({ message, action }: { message: string; action?: ReactNode }) {
  return (
    <div className="error-state" role="alert">
      <p className="error-title">{t('common.error.title')}</p>
      <p>{message}</p>
      {action}
    </div>
  );
}

export function ShortSha({ value }: { value: string }) {
  return <code title={value}>{value.slice(0, 8)}…</code>;
}
