import { useEffect, useRef, useState } from 'react';
import { api, errorText } from '../api';
import type { ImportReport, Settings, SettingsTest, SetupStatus } from '../types';

const stepNames = ['Модель', 'Данные', 'Готово'];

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
        <h1 id="wizard-title">Первый запуск</h1>
        <ol className="wizard-steps">
          {stepNames.map((name, index) => (
            <li key={name} aria-current={step === index + 1 ? 'step' : undefined}>
              {index + 1}. {name}
            </li>
          ))}
        </ol>

        {step === 1 && (
          <div className="wizard-step" data-testid="wizard-step-model">
            <h2>Модель и соединение</h2>
            <dl className="wizard-readout">
              <dt>Модель</dt>
              <dd data-testid="wizard-model">{settings?.model ?? 'не загружена'}</dd>
              <dt>Base URL</dt>
              <dd data-testid="wizard-base-url">{settings?.base_url ?? 'не загружен'}</dd>
              <dt>Переменная ключа</dt>
              <dd data-testid="wizard-key-env">{settings?.api_key_env ?? 'не загружена'}</dd>
              <dt>Ключ</dt>
              <dd data-testid="wizard-key-status">{settings?.key_configured ? 'настроен' : 'не задан'}</dd>
            </dl>
            <p className="wizard-hint">
              Значение ключа не показывается и не хранится в интерфейсе.
              Задайте переменную окружения {settings?.api_key_env ?? 'LISE_LLM_API_KEY'} на машине с lise.
            </p>
            <button type="button" data-testid="wizard-test" onClick={() => void check()} disabled={busy}>
              Проверить соединение
            </button>
            {test && (
              <p className="wizard-result" data-testid="wizard-test-result">
                {test.ok
                  ? `Соединение установлено: ${test.latency_ms} мс, модель ${test.model}`
                  : (test.error ?? 'Проверка соединения не удалась.')}
              </p>
            )}
          </div>
        )}

        {step === 2 && (
          <div className="wizard-step" data-testid="wizard-step-data">
            <h2>Данные</h2>
            <dl className="wizard-readout">
              <dt>Каталог данных</dt>
              <dd data-testid="wizard-data-dir">{status.data_dir}</dd>
              <dt>Конфиг</dt>
              <dd data-testid="wizard-config-path">{status.config_path}</dd>
              <dt>Статей сейчас</dt>
              <dd data-testid="wizard-papers">{status.papers}</dd>
            </dl>
            <p className="wizard-hint">Каталог данных создан и доступен только для чтения в этом окне.</p>
            <label className="field-label" htmlFor="wizard-pack">Путь к файлу .pack</label>
            <input id="wizard-pack" className="wizard-input" data-testid="wizard-pack-path"
              value={packPath} onChange={event => setPackPath(event.target.value)}
              placeholder="/data/packs/corpus.pack" autoComplete="off" />
            <button type="button" data-testid="wizard-import" onClick={() => void importPack()}
              disabled={busy || packPath.trim().length === 0}>
              Импортировать пак
            </button>
            {report && (
              <>
                <p className={`wizard-result${report.ok ? '' : ' bad'}`} data-testid="wizard-import-result">
                  {report.ok
                    ? `Импортировано записей: ${importedTotal(report)}. Связей: ${report.links}. Артефактов: ${report.artifacts}. Проверено цитат: ${report.quotes_checked}.`
                    : `Импорт отклонён: ${report.path}`}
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
            <h2>Готово</h2>
            <p>Модель и данные готовы. Нажмите «Начать работу», чтобы загрузить рабочее место.</p>
            <dl className="wizard-readout">
              <dt>Модель</dt>
              <dd data-testid="wizard-done-model">{settings?.model ?? 'не загружена'}</dd>
              <dt>Статей импортировано</dt>
              <dd data-testid="wizard-done-imported">{report ? importedTotal(report) : 0}</dd>
            </dl>
            <button type="button" className="primary" data-testid="wizard-finish" onClick={onFinished}>
              Начать работу
            </button>
          </div>
        )}

        {error && <p className="settings-error" role="alert" data-testid="wizard-error">{error}</p>}

        <div className="wizard-actions">
          <button type="button" data-testid="wizard-close" onClick={onClose}>Пропустить</button>
          {step > 1 && (
            <button type="button" data-testid="wizard-back" onClick={() => { setStep(s => (s - 1) as 1 | 2); setError(null); }}>
              Назад
            </button>
          )}
          {step < 3 && (
            <button type="button" className="primary" data-testid="wizard-next" onClick={() => setStep(s => (s + 1) as 2 | 3)}>
              Далее
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
