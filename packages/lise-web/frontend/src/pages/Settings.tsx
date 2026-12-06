import { useEffect, useRef, useState } from 'react';
import { api, errorText } from '../api';
import type { Settings, SettingsPatch, SettingsTest } from '../types';
import { useI18n } from '../i18n';

/** A separate screen toggled from TopBar; no router and no persisted key. */
export function SettingsPage({ initial, onClose, onLangChange }: {
  initial: Settings | null;
  onClose: () => void;
  onLangChange: (lang: 'ru' | 'en') => void;
}) {
  const { t } = useI18n();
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
      onLangChange(value.lang);
    }).catch((cause: unknown) => { if (active) setError(errorText(cause)); });
    return () => { active = false; };
  }, [initial, onLangChange]);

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
      onLangChange(lang);
    } catch (cause: unknown) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="settings-page" data-testid="settings-page" aria-labelledby="settings-title">
      <div className="settings-head">
        <h1 id="settings-title">{t('settings.title')}</h1>
        <button className="settings-back" type="button" data-testid="settings-close" onClick={onClose}>
          {t('settings.back')}
        </button>
      </div>
      <p className="settings-note">
        {t('settings.note')}
      </p>

      <dl className="settings-meta">
        <dt>{t('settings.key.env')}</dt>
        <dd data-testid="settings-key-env">{settings?.api_key_env ?? t('settings.not.loaded')}</dd>
        <dt>{t('settings.key.status')}</dt>
        <dd data-testid="settings-key-status">{settings?.key_configured ? t('settings.key.configured') : t('settings.key.missing')}</dd>
        <dt>{t('settings.config.path')}</dt>
        <dd data-testid="settings-config-path">{settings?.config_path ?? t('settings.not.loaded')}</dd>
        <dt>{t('settings.version')}</dt>
        <dd data-testid="settings-version">{settings?.version ?? t('settings.unknown')}</dd>
      </dl>

      <div className="settings-grid">
        <div className="settings-field">
          <label htmlFor="settings-model">{t('settings.model')}</label>
          <input id="settings-model" data-testid="settings-model" value={model}
            onChange={event => { invalidate(); setModel(event.target.value); }} />
        </div>
        <div className="settings-field">
          <label htmlFor="settings-base-url">{t('settings.base.url')}</label>
          <input id="settings-base-url" data-testid="settings-base-url" value={baseUrl}
            onChange={event => { invalidate(); setBaseUrl(event.target.value); }} />
        </div>
        <div className="settings-field">
          <label htmlFor="settings-lang">{t('settings.lang')}</label>
          <select id="settings-lang" data-testid="settings-lang" value={lang}
            onChange={event => { invalidate(); setLang(event.target.value === 'en' ? 'en' : 'ru'); }}>
            <option value="ru">{t('settings.lang.ru')}</option>
            <option value="en">{t('settings.lang.en')}</option>
          </select>
        </div>
        <div className="settings-field">
          <label htmlFor="settings-data-dir">{t('settings.data.dir')}</label>
          <input id="settings-data-dir" data-testid="settings-data-dir" value={dataDir}
            onChange={event => { invalidate(); setDataDir(event.target.value); }} />
        </div>
        <div className="settings-field">
          <label htmlFor="settings-api-key">{t('settings.api.key')}</label>
          <input id="settings-api-key" data-testid="settings-api-key" type="password"
            autoComplete="off" ref={keyRef} placeholder="••••••••" onChange={invalidate} />
        </div>
      </div>

      <div className="settings-actions">
        <button type="button" data-testid="settings-test" onClick={() => void check()} disabled={busy}>
          {t('settings.test')}
        </button>
        <button type="button" className="primary" data-testid="settings-save" onClick={() => void save()} disabled={busy}>
          {t('settings.save')}
        </button>
      </div>
      {test && (
        <p className="settings-status" data-testid="settings-test-result">
          {test.ok
            ? t('settings.test.ok', { ms: test.latency_ms, model: test.model })
            : (test.error ?? t('settings.test.failed'))}
        </p>
      )}
      {saved && <p className="settings-status" data-testid="settings-save-result">{t('settings.saved')}</p>}
      {error && <p className="settings-error" role="alert" data-testid="settings-error">{error}</p>}
    </section>
  );
}
