import { useEffect, useRef, useState } from 'react';
import { api, errorText } from '../api';
import type { Settings, SettingsPatch, SettingsTest } from '../types';

/** A separate screen toggled from TopBar; no router and no persisted key. */
export function SettingsPage({ initial, onClose }: {
  initial: Settings | null;
  onClose: () => void;
}) {
  const [settings, setSettings] = useState<Settings | null>(initial);
  const [model, setModel] = useState(initial?.model ?? '');
  const [baseUrl, setBaseUrl] = useState(initial?.base_url ?? '');
  const [lang, setLang] = useState<'ru' | 'en'>(initial?.lang ?? 'ru');
  const [dataDir, setDataDir] = useState(initial?.data_dir ?? '');
  const keyRef = useRef<HTMLInputElement>(null);
  const [test, setTest] = useState<SettingsTest | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const submittedRef = useRef<string | null>(null);

  function invalidate(): void {
    submittedRef.current = null;
  }

  useEffect(() => {
    if (initial) return;
    let active = true;
    void api.settings().then(value => {
      if (!active) return;
      setSettings(value);
      setModel(value.model);
      setBaseUrl(value.base_url);
      setLang(value.lang);
      setDataDir(value.data_dir);
    }).catch((cause: unknown) => { if (active) setError(errorText(cause)); });
    return () => { active = false; };
  }, [initial]);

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

  async function save(): Promise<void> {
    if (busy) return;
    const patch: SettingsPatch = {
      model: model.trim(),
      base_url: baseUrl.trim(),
      lang,
      data_dir: dataDir.trim(),
    };
    // A second click without editing the form is not a new submission.
    const signature = JSON.stringify(patch);
    if (submittedRef.current === signature) return;
    submittedRef.current = signature;
    setBusy(true);
    setError(null);
    setSaved(false);
    // Write-only: read, send and clear. The value never enters React state,
    // the DOM after submit, localStorage or the response we render.
    const key = keyRef.current?.value.trim() ?? '';
    if (keyRef.current) keyRef.current.value = '';
    if (key) patch.api_key = key;
    try {
      setSettings(await api.saveSettings(patch));
      setSaved(true);
    } catch (cause: unknown) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="settings-page" data-testid="settings-page" aria-labelledby="settings-title">
      <div className="settings-head">
        <h1 id="settings-title">Настройки</h1>
        <button className="settings-back" type="button" data-testid="settings-close" onClick={onClose}>
          Вернуться в рабочее место
        </button>
      </div>
      <p className="settings-note">
        Настройки хранятся локально. Ключ модели не отображается и не сохраняется в интерфейсе:
        задайте переменную окружения или введите значение один раз для записи.
      </p>

      <dl className="settings-meta">
        <dt>Переменная ключа</dt>
        <dd data-testid="settings-key-env">{settings?.api_key_env ?? 'не загружено'}</dd>
        <dt>Состояние ключа</dt>
        <dd data-testid="settings-key-status">{settings?.key_configured ? 'настроен' : 'не задан'}</dd>
        <dt>Путь конфига</dt>
        <dd data-testid="settings-config-path">{settings?.config_path ?? 'не загружено'}</dd>
        <dt>Версия</dt>
        <dd data-testid="settings-version">{settings?.version ?? 'неизвестна'}</dd>
      </dl>

      <div className="settings-grid">
        <div className="settings-field">
          <label htmlFor="settings-model">Модель</label>
          <input id="settings-model" data-testid="settings-model" value={model}
            onChange={event => { invalidate(); setModel(event.target.value); }} />
        </div>
        <div className="settings-field">
          <label htmlFor="settings-base-url">Base URL</label>
          <input id="settings-base-url" data-testid="settings-base-url" value={baseUrl}
            onChange={event => { invalidate(); setBaseUrl(event.target.value); }} />
        </div>
        <div className="settings-field">
          <label htmlFor="settings-lang">Язык интерфейса</label>
          <select id="settings-lang" data-testid="settings-lang" value={lang}
            onChange={event => { invalidate(); setLang(event.target.value === 'en' ? 'en' : 'ru'); }}>
            <option value="ru">Русский</option>
            <option value="en">English</option>
          </select>
        </div>
        <div className="settings-field">
          <label htmlFor="settings-data-dir">Каталог данных</label>
          <input id="settings-data-dir" data-testid="settings-data-dir" value={dataDir}
            onChange={event => { invalidate(); setDataDir(event.target.value); }} />
        </div>
        <div className="settings-field">
          <label htmlFor="settings-api-key">Новый ключ (не отображается)</label>
          <input id="settings-api-key" data-testid="settings-api-key" type="password"
            autoComplete="off" ref={keyRef} placeholder="••••••••" onChange={invalidate} />
        </div>
      </div>

      <div className="settings-actions">
        <button type="button" data-testid="settings-test" onClick={() => void check()} disabled={busy}>
          Проверить соединение
        </button>
        <button type="button" className="primary" data-testid="settings-save" onClick={() => void save()} disabled={busy}>
          Сохранить
        </button>
      </div>
      {test && (
        <p className="settings-status" data-testid="settings-test-result">
          {test.ok
            ? `Соединение установлено: ${test.latency_ms} мс, модель ${test.model}`
            : (test.error ?? 'Проверка соединения не удалась.')}
        </p>
      )}
      {saved && <p className="settings-status" data-testid="settings-save-result">Сохранено. Ключ в ответе не возвращён.</p>}
      {error && <p className="settings-error" role="alert" data-testid="settings-error">{error}</p>}
    </section>
  );
}
