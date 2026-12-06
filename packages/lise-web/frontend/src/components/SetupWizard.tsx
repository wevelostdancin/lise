import { useEffect, useRef, useState } from 'react';
import { api, errorText } from '../api';
import type { ImportReport, Settings, SettingsTest, SetupStatus } from '../types';
import { useI18n, type Key } from '../i18n';

const stepKeys: Key[] = ['wizard.step.model', 'wizard.step.data', 'wizard.step.done'];

function importedTotal(report: ImportReport): number {
  return Object.values(report.imported).reduce((sum, count) => sum + count, 0);
}

/** First-run overlay. Esc closes it; Tab is trapped inside until it closes. */
export function SetupWizard({ status, settings, onClose, onFinished }: {
  status: SetupStatus;
  settings: Settings | null;
  onClose: () => void;
  onFinished: () => void;
}) {
  const { t } = useI18n();
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [test, setTest] = useState<SettingsTest | null>(null);
  const [packPath, setPackPath] = useState('');
  const [report, setReport] = useState<ImportReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useEffect(() => {
    const node = dialogRef.current;
    if (!node) return;
    const dialog = node;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const focusables = () => Array.from(dialog.querySelectorAll<HTMLElement>(
      'button:not(:disabled):not([hidden]), input:not(:disabled):not([hidden]),'
      + ' select:not(:disabled):not([hidden]), a[href]:not([hidden])',
    )).filter(element => element.getClientRects().length > 0);
    focusables()[0]?.focus();
    function onKey(event: KeyboardEvent): void {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeRef.current();
        return;
      }
      if (event.key !== 'Tab') return;
      const items = focusables();
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      } else if (!dialog.contains(document.activeElement)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    }
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      const gear = document.querySelector<HTMLElement>('[data-testid="settings-toggle"]');
      (gear ?? previous)?.focus();
    };
  }, []);

  async function check(): Promise<void> {
    setBusy(true);
    setError(null);
    setTest(null);
    try {
      setTest(await api.testSettings());
    } catch (cause: unknown) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  }

  async function importPack(): Promise<void> {
    setBusy(true);
    setError(null);
    setReport(null);
    try {
      setReport(await api.importPack(packPath.trim()));
    } catch (cause: unknown) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="wizard-backdrop">
      <div className="wizard-dialog" ref={dialogRef} role="dialog" aria-modal="true"
        aria-labelledby="wizard-title" data-testid="setup-wizard">
        <h1 id="wizard-title">{t('wizard.title')}</h1>
        <ol className="wizard-steps">
          {stepKeys.map((key, index) => (
            <li key={key} aria-current={step === index + 1 ? 'step' : undefined}>
              {index + 1}. {t(key)}
            </li>
          ))}
        </ol>

        {step === 1 && (
          <div className="wizard-step" data-testid="wizard-step-model">
            <h2>{t('wizard.model.title')}</h2>
            <dl className="wizard-readout">
              <dt>{t('settings.model')}</dt>
              <dd data-testid="wizard-model">{settings?.model ?? t('wizard.model.not.loaded')}</dd>
              <dt>{t('settings.base.url')}</dt>
              <dd data-testid="wizard-base-url">{settings?.base_url ?? t('wizard.base.url.not.loaded')}</dd>
              <dt>{t('settings.key.env')}</dt>
              <dd data-testid="wizard-key-env">{settings?.api_key_env ?? t('wizard.key.env.not.loaded')}</dd>
              <dt>{t('wizard.key')}</dt>
              <dd data-testid="wizard-key-status">{settings?.key_configured ? t('settings.key.configured') : t('settings.key.missing')}</dd>
            </dl>
            <p className="wizard-hint">
              {t('wizard.hint', { env: settings?.api_key_env ?? 'LISE_LLM_API_KEY' })}
            </p>
            <button type="button" data-testid="wizard-test" onClick={() => void check()} disabled={busy}>
              {t('settings.test')}
            </button>
            {test && (
              <p className="wizard-result" data-testid="wizard-test-result">
                {test.ok
                  ? t('settings.test.ok', { ms: test.latency_ms, model: test.model })
                  : (test.error ?? t('settings.test.failed'))}
              </p>
            )}
          </div>
        )}

        {step === 2 && (
          <div className="wizard-step" data-testid="wizard-step-data">
            <h2>{t('wizard.data.title')}</h2>
            <dl className="wizard-readout">
              <dt>{t('settings.data.dir')}</dt>
              <dd data-testid="wizard-data-dir">{status.data_dir}</dd>
              <dt>{t('wizard.config')}</dt>
              <dd data-testid="wizard-config-path">{status.config_path}</dd>
              <dt>{t('wizard.papers')}</dt>
              <dd data-testid="wizard-papers">{status.papers}</dd>
            </dl>
            <p className="wizard-hint">{t('wizard.data.hint')}</p>
            <label className="field-label" htmlFor="wizard-pack">{t('wizard.pack.label')}</label>
            <input id="wizard-pack" className="wizard-input" data-testid="wizard-pack-path"
              value={packPath} onChange={event => setPackPath(event.target.value)}
              placeholder="/data/packs/corpus.pack" autoComplete="off" />
            <button type="button" data-testid="wizard-import" onClick={() => void importPack()}
              disabled={busy || packPath.trim().length === 0}>
              {t('wizard.import')}
            </button>
            {report && (
              <>
                <p className={`wizard-result${report.ok ? '' : ' bad'}`} data-testid="wizard-import-result">
                  {report.ok
                    ? t('wizard.import.ok', { total: importedTotal(report), links: report.links, artifacts: report.artifacts, quotes: report.quotes_checked })
                    : t('wizard.import.bad', { path: report.path })}
                </p>
                {report.ok && (
                  <ul className="wizard-import-kinds" data-testid="wizard-import-kinds">
                    {Object.entries(report.imported).map(([kind, count]) => (
                      <li key={kind}>{kind}: {count}</li>
                    ))}
                  </ul>
                )}
              </>
            )}
          </div>
        )}

        {step === 3 && (
          <div className="wizard-step" data-testid="wizard-step-done">
            <h2>{t('wizard.done.title')}</h2>
            <p>{t('wizard.done.body', { action: t('wizard.finish') })}</p>
            <dl className="wizard-readout">
              <dt>{t('settings.model')}</dt>
              <dd data-testid="wizard-done-model">{settings?.model ?? t('wizard.model.not.loaded')}</dd>
              <dt>{t('wizard.done.imported')}</dt>
              <dd data-testid="wizard-done-imported">{report ? importedTotal(report) : 0}</dd>
            </dl>
            <button type="button" className="primary" data-testid="wizard-finish" onClick={onFinished}>
              {t('wizard.finish')}
            </button>
          </div>
        )}

        {error && <p className="settings-error" role="alert" data-testid="wizard-error">{error}</p>}

        <div className="wizard-actions">
          <button type="button" data-testid="wizard-close" onClick={onClose}>{t('wizard.skip')}</button>
          {step > 1 && (
            <button type="button" data-testid="wizard-back" onClick={() => { setStep(s => (s - 1) as 1 | 2); setError(null); }}>
              {t('wizard.back')}
            </button>
          )}
          {step < 3 && (
            <button type="button" className="primary" data-testid="wizard-next" onClick={() => setStep(s => (s + 1) as 2 | 3)}>
              {t('wizard.next')}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
