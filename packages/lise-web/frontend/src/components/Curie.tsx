import { Fragment, type ReactElement } from 'react';

/** Split a token at its separators and offer a break point at each one. */
function broken(value: string, separators: RegExp): ReactElement[] {
  const pieces = value.split(separators);
  return pieces.map((piece, index) => (
    <Fragment key={piece + '-' + index}>
      {index > 0 && <wbr />}
      {piece}
    </Fragment>
  ));
}

/** A CURIE that breaks after ':' or '/', never in the middle of a word. */
export function Curie({ value }: { value: string }) {
  return <code className="curie">{broken(value, /(?<=[:/])/)}</code>;
}

/** A snake_case facet kind that may wrap at its underscores. */
export function Breakable({ value }: { value: string }) {
  return <span className="fact-kind">{broken(value, /(?<=_)/)}</span>;
}

