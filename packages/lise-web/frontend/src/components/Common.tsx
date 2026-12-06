import type { ReactNode } from 'react';

export function verdictWord(verdict: string): string {
  if (verdict === 'contradiction') return 'противоречие';
  if (verdict === 'conditional_divergence') return 'условное расхождение';
  return verdict;
}

export function verdictClass(verdict: string): string {
  if (verdict === 'contradiction') return 'refutes';
  if (verdict === 'conditional_divergence') return 'neutral';
  return 'neutral';
}

const flagTitles: Record<string, string> = {
  ortholog_site_mismatch: 'Неконсервативный сайт ортолога',
  ortholog_domain_divergence: 'Расхождение функционального домена',
  off_target_activity: 'Off-target активность в рабочей дозе',
  unreachable_localization: 'Недостижимая локализация',
  low_structure_confidence: 'Низкая уверенность структуры',
  no_experimental_structure: 'Только модель AlphaFold',
  ortholog_missing: 'Ортолог не найден',
  dosage_not_comparable: 'Доза не сопоставима с концентрацией',
};

export function flagTitle(kind: string): string {
  return flagTitles[kind] ?? kind;
}

const axisTitles: Record<string, string> = {
  dosage: 'дозировка', timepoint: 'время', population: 'популяция',
  study_type: 'тип исследования', outcome: 'исход', system: 'система',
};

export function axisLabel(axis: string): string {
  return axisTitles[axis] ?? axis;
}

const runStatusText: Record<string, string> = {
  running: 'выполняется',
  completed: 'завершён',
  failed: 'ошибка',
  cancelled: 'остановлен',
};

export function runStatusLabel(status: string): string {
  return runStatusText[status] ?? status;
}

export function plural(value: number, forms: [string, string, string]): string {
  const n = Math.abs(value) % 100;
  const last = n % 10;
  if (n > 10 && n < 20) return forms[2];
  if (last === 1) return forms[0];
  if (last >= 2 && last <= 4) return forms[1];
  return forms[2];
}

export function num(value: unknown): string {
  return typeof value === 'number' ? value.toLocaleString('ru-RU') : '—';
}

export function Skeleton({ rows = 3, label }: { rows?: number; label: string }) {
  return (
    <div className="skeleton" role="status" aria-label={label}>
      {Array.from({ length: rows }, (_, i) => <span key={i} className="skeleton-line" style={{ width: String(92 - i * 13) + '%' }} />)}
      <span className="sr-only">Загрузка: {label}</span>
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
      <p className="error-title">Представление не удалось загрузить</p>
      <p>{message}</p>
      {action}
    </div>
  );
}

export function ShortSha({ value }: { value: string }) {
  return <code title={value}>{value.slice(0, 8)}…</code>;
}
