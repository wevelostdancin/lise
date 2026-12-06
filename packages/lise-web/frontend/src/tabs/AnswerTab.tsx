import { Fragment, type ReactNode } from 'react';
import type { Phase } from '../hooks/useRun';
import type { AnswerCitation, AnswerCounts, AnswerResponse } from '../types';
import { num } from '../components/Common';

const counterLabels: Array<[keyof AnswerCounts, string]> = [
  ['confirmed', 'подтверждено'],
  ['conflicts', 'конфликты'],
  ['nulls', 'нулевые'],
  ['risks', 'риски'],
];

const coverageLabels: Record<string, string> = {
  identified: 'найдено',
  screened: 'отобрано',
  eligible: 'подходящих',
  included: 'включено',
  full_text_claims: 'утверждений из полных текстов',
  abstract_claims: 'утверждений из абстрактов',
  table_claims: 'утверждений из таблиц',
  supplement_claims: 'утверждений из сапплементов',
  compared_claims: 'сравнено',
  contradictions: 'противоречий',
  conditional_divergences: 'условных расхождений',
};

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/** Bare [claim_id] is the backend marker; the two prefixes and [1] are tolerated. */
function markerPattern(citations: AnswerCitation[]): RegExp | null {
  const ids = [...new Set(citations.map(citation => citation.claim_id))];
  if (!ids.length) return null;
  return new RegExp(
    '(\\*\\*[^*]+\\*\\*|`[^`]+`|\\[(?:@|cite:)?(?:' + ids.map(escapeRegExp).join('|') + '|\\d+)\\])',
    'g',
  );
}

function plainInline(text: string, key: { value: number }): ReactNode[] {
  if (!text) return [];
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).filter(Boolean).map(part => {
    const keyValue = 'p' + key.value++;
    if (part.startsWith('**') && part.endsWith('**')) {
      return <strong key={keyValue}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith('`') && part.endsWith('`')) return <code key={keyValue}>{part.slice(1, -1)}</code>;
    return <Fragment key={keyValue}>{part}</Fragment>;
  });
}

/** React text nodes only: no HTML is ever parsed or injected. */
function inline(text: string, citations: AnswerCitation[], onCitation: (claimId: string) => void): ReactNode[] {
  const key = { value: 0 };
  const pattern = markerPattern(citations);
  const byId = new Map(citations.map(citation => [citation.claim_id, citation] as const));
  if (!pattern) return plainInline(text, key);
  const nodes: ReactNode[] = [];
  let cursor = 0;
  for (const match of text.matchAll(pattern)) {
    const at = match.index ?? 0;
    nodes.push(...plainInline(text.slice(cursor, at), key));
    const token = match[0];
    if (token.startsWith('**') || token.startsWith('`')) {
      nodes.push(...plainInline(token, key));
      cursor = at + token.length;
      continue;
    }
    const raw = token.slice(1, -1).replace(/^(?:@|cite:)/, '');
    const citation = byId.get(raw) ?? (/^\d+$/.test(raw) ? citations[Number(raw) - 1] : undefined);
    if (citation) {
      const id = citation.claim_id;
      nodes.push(
        <button
          key={'c' + key.value++}
          type="button"
          className="citation-chip"
          data-testid="citation-chip"
          data-claim-id={id}
          title={id + ' · ' + citation.quote}
          onClick={() => onCitation(id)}
        >
          {id.length > 12 ? id.slice(0, 10) + '…' : id}
        </button>,
      );
    } else {
      nodes.push(<Fragment key={'t' + key.value++}>{token}</Fragment>);
    }
    cursor = at + token.length;
  }
  nodes.push(...plainInline(text.slice(cursor), key));
  return nodes;
}

type Block =
  | { kind: 'heading'; level: number; text: string }
  | { kind: 'list'; ordered: boolean; items: string[] }
  | { kind: 'table'; header: string[]; rows: string[][] }
  | { kind: 'quote'; text: string }
  | { kind: 'code'; lines: string[] }
  | { kind: 'paragraph'; text: string };

function cells(line: string): string[] {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(cell => cell.trim());
}

function isSeparator(line: string): boolean {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '');
  return trimmed.includes('-') && /^[\s:?|-]+$/.test(trimmed);
}

function isBlockStart(line: string): boolean {
  return /^#{1,4}\s/.test(line) || /^\s*([-*+]|\d+[.)])\s+/.test(line)
    || /^\s*\|/.test(line) || /^>\s?/.test(line) || line.startsWith('```');
}

function parseBlocks(markdown: string): Block[] {
  const lines = markdown.replace(/\r\n/g, '\n').split('\n');
  const blocks: Block[] = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) { index += 1; continue; }
    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      blocks.push({ kind: 'heading', level: heading[1].length, text: heading[2] });
      index += 1;
      continue;
    }
    if (line.startsWith('```')) {
      const code: string[] = [];
      index += 1;
      while (index < lines.length && !lines[index].startsWith('```')) code.push(lines[index++]);
      index += 1;
      blocks.push({ kind: 'code', lines: code });
      continue;
    }
    if (/^\s*\|/.test(line) && index + 1 < lines.length && isSeparator(lines[index + 1])) {
      const header = cells(line);
      index += 2;
      const rows: string[][] = [];
      while (index < lines.length && /^\s*\|/.test(lines[index])) rows.push(cells(lines[index++]));
      blocks.push({ kind: 'table', header, rows });
      continue;
    }
    const unordered = line.match(/^\s*[-*+]\s+(.*)$/);
    const ordered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (unordered || ordered) {
      const items: string[] = [];
      const isOrdered = !!ordered;
      while (index < lines.length) {
        const item = isOrdered ? lines[index].match(/^\s*\d+[.)]\s+(.*)$/) : lines[index].match(/^\s*[-*+]\s+(.*)$/);
        if (!item) break;
        items.push(item[1]);
        index += 1;
      }
      blocks.push({ kind: 'list', ordered: isOrdered, items });
      continue;
    }
    if (/^>\s?/.test(line)) {
      const quote: string[] = [];
      while (index < lines.length && /^>\s?/.test(lines[index])) quote.push(lines[index++].replace(/^>\s?/, ''));
      blocks.push({ kind: 'quote', text: quote.join(' ') });
      continue;
    }
    const paragraph = [line];
    index += 1;
    while (index < lines.length && lines[index].trim() && !isBlockStart(lines[index])) paragraph.push(lines[index++]);
    blocks.push({ kind: 'paragraph', text: paragraph.join(' ') });
  }
  return blocks;
}

function verdictOf(markdown: string): string {
  const lines = markdown.replace(/\r\n/g, '\n').split('\n');
  const verdictAt = lines.findIndex(line => /^##\s+Verdict/i.test(line.trim()));
  const candidates = verdictAt >= 0 ? lines.slice(verdictAt + 1) : lines;
  const first = candidates.find(line => line.trim() && !/^#/.test(line.trim())) ?? '';
  return first.replace(/\*\*/g, '').replace(/\s*\[[^\]]+\]/g, '').trim()
    || 'Ответ пока не сформирован.';
}

function generatedAt(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('ru-RU');
}

export function AnswerTab({ answer, error, phase, runId, onCitation }: {
  answer: AnswerResponse | null;
  error: string | null;
  phase: Phase;
  runId: string | null;
  onCitation: (claimId: string) => void;
}) {
  if (!answer && phase === 'failed') {
    return (
      <div className="tab-content">
        <div className="error-state" role="alert" data-testid="answer-error">
          <p className="error-title">Запуск завершился ошибкой. Ответ не собран.</p>
          <p>{error ?? 'Проверьте ошибку запуска и начните новый.'}</p>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="tab-content">
        <div className="error-state" role="alert" data-testid="answer-error">
          <p className="error-title">Провенанс недоступен. Ответ не показан.</p>
          <p>{error}</p>
          <p className="next-action">Перезапустите операцию или откройте другой завершённый запуск.</p>
        </div>
      </div>
    );
  }

  if (!answer) {
    return (
      <div className="tab-content">
        <p className="rail-quiet" role="status">Ответ готовится вместе с запуском. Пока идут волны, смотрите доказательства в соседних вкладках.</p>
      </div>
    );
  }

  const total = counterLabels.reduce((sum, [key]) => sum + (answer.counts[key] ?? 0), 0);
  const empty = answer.citations.length === 0 && total === 0;
  const blocks = parseBlocks(answer.markdown);

  return (
    <div className="tab-content answer-tab">
      <div className="answer-head">
        <div>
          <p className="answer-eyebrow">детерминированный ответ · без LLM-синтеза</p>
          <p className="answer-verdict" data-testid="answer-verdict">{verdictOf(answer.markdown)}</p>
        </div>
        <div className="answer-download-wrap">
          {runId && (
            <a
              className="export-link"
              data-testid="answer-download"
              href={'/api/runs/' + encodeURIComponent(runId) + '/answer.md'}
              download={'lise-answer-' + runId + '.md'}
            >
              Скачать .md
            </a>
          )}
          <span className="source-note">сформирован {generatedAt(answer.generated_at)}</span>
        </div>
      </div>

      <div className="answer-counters" aria-label="Счётчики ответа">
        {counterLabels.map(([key, label]) => (
          <span className={'answer-count ' + key} key={key}>
            <b data-testid={'answer-count-' + key}>{num(answer.counts[key] ?? 0)}</b>
            <span>{label}</span>
          </span>
        ))}
      </div>

      <div className="answer-coverage" aria-label="Покрытие корпуса">
        {Object.entries(answer.coverage).map(([key, value]) => (
          <span key={key}>{coverageLabels[key] ?? key}: <b>{num(value)}</b></span>
        ))}
      </div>

      {empty && (
        <div className="empty-state" data-testid="answer-empty">
          <p className="empty-title">Ответ пуст: в корпусе нет утверждений с проверенными смещениями.</p>
          <p>Цитат и счётчиков нет — это честный результат, а не сбой. Проверьте фильтры запуска или задайте более узкий вопрос.</p>
        </div>
      )}

      <div className="answer-markdown" data-testid="answer-body">
        {blocks.map((block, index) => {
          switch (block.kind) {
            case 'heading': {
              const Tag = block.level <= 1 ? 'h2' : block.level === 2 ? 'h3' : 'h4';
              return <Tag key={index}>{inline(block.text, answer.citations, onCitation)}</Tag>;
            }
            case 'list': {
              const items = block.items.map((item, itemIndex) => (
                <li key={itemIndex}>{inline(item, answer.citations, onCitation)}</li>
              ));
              return block.ordered
                ? <ol key={index}>{items}</ol>
                : <ul key={index}>{items}</ul>;
            }
            case 'table':
              return (
                <div className="table-wrap" tabIndex={0} role="region" aria-label="Таблица ответа" key={index}>
                  <table>
                    <thead><tr>{block.header.map((cell, i) => <th scope="col" key={i}>{inline(cell, answer.citations, onCitation)}</th>)}</tr></thead>
                    <tbody>
                      {block.rows.map((row, rowIndex) => (
                        <tr key={rowIndex}>{row.map((cell, i) => <td key={i}>{inline(cell, answer.citations, onCitation)}</td>)}</tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              );
            case 'code':
              return <pre key={index}><code>{block.lines.join('\n')}</code></pre>;
            case 'quote':
              return <blockquote key={index}>{inline(block.text, answer.citations, onCitation)}</blockquote>;
            default:
              return <p key={index}>{inline(block.text, answer.citations, onCitation)}</p>;
          }
        })}
      </div>
    </div>
  );
}
