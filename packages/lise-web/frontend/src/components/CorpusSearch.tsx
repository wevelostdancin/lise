import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { ApiError, api, errorText } from '../api';
import type { SearchKind, SearchResult } from '../types';
import { useI18n } from '../i18n';

const LIMIT = 20;
const DEBOUNCE_MS = 250;

export function CorpusSearch({ onOpenClaim }: { onOpenClaim: (claimId: string) => void }) {
  const { t } = useI18n();
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState<SearchKind>('claims');
  const [results, setResults] = useState<SearchResult[]>([]);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState(-1);
  const [paper, setPaper] = useState<SearchResult | null>(null);
  const generationRef = useRef(0);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    generationRef.current += 1;
    const generation = generationRef.current;
    const trimmed = query.trim();
    setPaper(null);
    setActive(-1);
    setResults([]);
    setError(null);
    if (!trimmed) {
      setLoading(false);
      setOpen(false);
      return;
    }
    setLoading(true);
    setOpen(true);
    const timer = window.setTimeout(() => {
      void api.search(trimmed, kind, LIMIT).then(reply => {
        if (generation !== generationRef.current) return;
        setResults(reply.results);
        setLoading(false);
      }).catch((reason: unknown) => {
        if (generation !== generationRef.current) return;
        setLoading(false);
        setError(reason instanceof ApiError && reason.status === 422
          ? t('search.error.422')
          : errorText(reason));
      });
    }, DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [query, kind]);

  useEffect(() => {
    function onKey(event: globalThis.KeyboardEvent) {
      if (event.key === 'Escape') setOpen(false);
    }
    function onPointer(event: MouseEvent) {
      if (!containerRef.current?.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onPointer);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onPointer);
    };
  }, []);

  function choose(result: SearchResult) {
    if (result.kind === 'claim') {
      setOpen(false);
      onOpenClaim(result.id);
    } else {
      // A paper has no verified quote in the search payload: show its own
      // panel instead of inventing a provenance the drawer cannot prove.
      setPaper(result);
      setOpen(true);
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!results.length) return;
      setOpen(true);
      const step = event.key === 'ArrowDown' ? 1 : -1;
      setActive(current => (current + step + results.length) % results.length);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      const target = active >= 0 ? results[active] : results[0];
      if (target) choose(target);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      setOpen(false);
    }
  }

  const showOptions = open && !loading && !error && !paper && results.length > 0;
  const activeId = showOptions && active >= 0 ? 'corpus-search-option-' + active : undefined;

  return (
    <div className="corpus-search" ref={containerRef} role="search">
      <label className="sr-only" htmlFor="corpus-search-input">{t('search.aria')}</label>
      <input
        id="corpus-search-input"
        data-testid="search-input"
        role="combobox"
        type="search"
        autoComplete="off"
        maxLength={200}
        placeholder={t('search.aria')}
        value={query}
        onChange={event => setQuery(event.target.value)}
        onKeyDown={onKeyDown}
        onFocus={() => { if (query.trim()) setOpen(true); }}
        aria-expanded={open}
        aria-controls="corpus-search-panel"
        aria-activedescendant={activeId}
      />
      <div className="search-kinds" role="group" aria-label={t('search.kinds.aria')}>
        {(['claims', 'papers'] as const).map(value => (
          <button
            key={value}
            type="button"
            data-testid={'search-kind-' + value}
            aria-pressed={kind === value}
            className={kind === value ? 'search-kind on' : 'search-kind'}
            onClick={() => setKind(value)}
          >
            {t(value === 'claims' ? 'search.kind.claims' : 'search.kind.papers')}
          </button>
        ))}
      </div>
      {open && (
        <div className="search-panel" id="corpus-search-panel" data-testid="search-panel"
          role={showOptions ? 'listbox' : 'region'} aria-label={t('search.panel.aria')}>
          {loading ? (
            <p className="rail-quiet" role="status">{t('search.loading')}</p>
          ) : error ? (
            <p className="search-error" role="alert" data-testid="search-error">{error}</p>
          ) : paper ? (
            <div className="paper-panel" data-testid="paper-panel">
              <p className="paper-panel-title">{paper.title}</p>
              <p className="paper-panel-snippet">{paper.snippet}</p>
              <p className="source-note">{t('search.paper.note', { id: paper.id, score: paper.score.toFixed(2) })}</p>
              <button
                type="button"
                className="filter"
                onClick={() => { setQuery(paper.title); setKind('claims'); setPaper(null); }}
              >
                {t('search.paper.find')}
              </button>
            </div>
          ) : results.length === 0 ? (
            <p className="rail-quiet" data-testid="search-empty">{t('search.empty')}</p>
          ) : (
            <ul className="search-results" role="presentation">
              {results.map((result, index) => (
                <li key={result.kind + result.id} role="presentation">
                  <button
                    type="button"
                    role="option"
                    id={'corpus-search-option-' + index}
                    aria-selected={index === active}
                    className={index === active ? 'search-result on' : 'search-result'}
                    data-testid="search-result"
                    onClick={() => choose(result)}
                  >
                    <span className="search-result-title">{result.title}</span>
                    <span className="search-result-snippet">{result.snippet}</span>
                    <span className="search-result-meta">
                      {result.kind === 'claim' ? t('search.result.claim') : t('search.result.paper')} · {result.score.toFixed(2)} · {result.id}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
