import { createContext, createElement, useContext, useEffect, useMemo, type ReactNode } from 'react';
import { ru } from './ru';
import { en } from './en';

export type Lang = 'ru' | 'en';
export type Key = keyof typeof ru;
export type Vars = Record<string, string | number>;

const dictionaries: Record<Lang, Record<Key, string>> = { ru, en };
let current: Lang = 'ru';

/** The global language is used by non-React modules (api, hooks, formatters). */
export function currentLang(): Lang { return current; }
export function setLang(lang: Lang): void {
  current = lang;
  if (typeof document !== 'undefined') document.documentElement.lang = lang;
}

/** Pure translation with {var} interpolation; unknown keys fall back to their key. */
export function translate(lang: Lang, key: Key, vars?: Vars): string {
  const value = dictionaries[lang][key] ?? key;
  if (!vars) return value;
  return value.replace(/\{(\w+)\}/g, (match, name: string) =>
    Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match);
}

/** Bound to the global language: for code outside the React tree. */
export function t(key: Key, vars?: Vars): string { return translate(current, key, vars); }

/** Russian has three plural forms; English uses one/two forms from the same keys. */
export function pluralOf(lang: Lang, value: number, forms: [string, string, string]): string {
  if (lang === 'en') return value === 1 ? forms[0] : forms[2];
  const n = Math.abs(value) % 100;
  const last = n % 10;
  if (n > 10 && n < 20) return forms[2];
  if (last === 1) return forms[0];
  if (last >= 2 && last <= 4) return forms[1];
  return forms[2];
}

export interface I18nValue {
  lang: Lang;
  t: (key: Key, vars?: Vars) => string;
  p: (value: number, one: Key, few: Key, many: Key) => string;
  setLang: (lang: Lang) => void;
}

const fallback: I18nValue = {
  lang: current,
  t,
  p: (value, one, few, many) => pluralOf(current, value, [t(one), t(few), t(many)]),
  setLang,
};

export const I18nContext = createContext<I18nValue>(fallback);

/** The provider keeps React strings in step with the global language used by api/hooks. */
export function I18nProvider({ lang, children }: { lang: Lang; children: ReactNode }) {
  const value = useMemo<I18nValue>(() => ({
    lang,
    t: (key, vars) => translate(lang, key, vars),
    p: (value, one, few, many) => pluralOf(lang, value, [translate(lang, one), translate(lang, few), translate(lang, many)]),
    setLang,
  }), [lang]);
  useEffect(() => { setLang(lang); }, [lang]);
  return createElement(I18nContext.Provider, { value }, children);
}

export function useI18n(): I18nValue { return useContext(I18nContext); }
