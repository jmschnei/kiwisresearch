import { Fragment, useEffect, useMemo, useRef } from 'react';

const KEYWORDS = new Set(
  'False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield'.split(' '),
);
const BUILTINS = new Set(
  'print len range enumerate zip dict list set tuple int float str bool open sum min max abs round sorted isinstance super map filter any all type'.split(' '),
);

// strings first (triple-quoted before single-quoted), then comments, decorators, numbers and words
const TOKEN = /("""[\s\S]*?"""|'''[\s\S]*?'''|[rbfuRBFU]{0,2}"(?:\\.|[^"\\\n])*"|[rbfuRBFU]{0,2}'(?:\\.|[^'\\\n])*')|(#[^\n]*)|(@[\w.]+)|(\b\d+(?:\.\d+)?(?:[eE][-+]?\d+)?\b)|([A-Za-z_]\w*)/g;

const CLS = {
  string: 'text-cyber-green',
  comment: 'text-gray-500 italic',
  decorator: 'text-cyber-pink',
  number: 'text-cyber-orange',
  keyword: 'text-cyber-purple',
  builtin: 'text-cyber-cyan',
} as const;

type Piece = { text: string; cls?: string };

/** Python source split into lines of coloured pieces (a token spanning lines, e.g. a docstring, is split per line). */
function highlight(code: string): Piece[][] {
  const pieces: Piece[] = [];
  let last = 0;
  for (const m of code.matchAll(TOKEN)) {
    if (m.index! > last) pieces.push({ text: code.slice(last, m.index) });
    const [tok, str, com, dec, num, word] = m;
    const cls = str ? CLS.string : com ? CLS.comment : dec ? CLS.decorator : num ? CLS.number
      : word && KEYWORDS.has(word) ? CLS.keyword : word && BUILTINS.has(word) ? CLS.builtin : undefined;
    pieces.push({ text: tok, cls });
    last = m.index! + tok.length;
  }
  if (last < code.length) pieces.push({ text: code.slice(last) });

  const lines: Piece[][] = [[]];
  for (const p of pieces) {
    p.text.split('\n').forEach((part, i) => {
      if (i > 0) lines.push([]);
      if (part) lines.at(-1)!.push({ text: part, cls: p.cls });
    });
  }
  return lines;
}

/** Line numbers of the script named in a Python traceback (`File "experiment.py", line 42`). */
export function errorLines(traceback: string | undefined, file = 'experiment.py'): number[] {
  if (!traceback) return [];
  const re = new RegExp(`File "[^"]*${file.replace('.', '\\.')}", line (\\d+)`, 'g');
  return [...traceback.matchAll(re)].map((m) => Number(m[1]));
}

interface Props {
  code: string;
  /** 1-based lines to mark (e.g. from the traceback) */
  marked?: number[];
  maxHeight?: string;
}

export function CodeBlock({ code, marked = [], maxHeight = 'max-h-[480px]' }: Props) {
  const lines = useMemo(() => highlight(code), [code]);
  const marks = new Set(marked);
  const width = String(lines.length).length;
  const box = useRef<HTMLDivElement>(null);
  const first = marked.length ? Math.min(...marked) : 0;
  useEffect(() => {  // bring the failing line into view
    const el = box.current?.querySelector<HTMLElement>(`[data-line="${first}"]`);
    if (box.current && el) box.current.scrollTop = Math.max(0, el.offsetTop - box.current.clientHeight / 3);
  }, [first, code]);
  return (
    <div ref={box} className={`relative terminal-font text-[11px] leading-[1.55] bg-dark-primary/60 rounded-lg border border-dark-primary/40 overflow-auto ${maxHeight}`}>
      <pre className="py-2 min-w-max">
        {lines.map((line, i) => (
          <div key={i} data-line={i + 1} className={`flex pr-4 ${marks.has(i + 1) ? 'bg-cyber-red/15 border-l-2 border-cyber-red' : 'border-l-2 border-transparent'}`}>
            <span className="select-none text-gray-600 text-right pl-2 pr-3" style={{ minWidth: `${width + 2}ch` }}>{i + 1}</span>
            <span className="text-gray-300 whitespace-pre">
              {line.length === 0 ? ' ' : line.map((p, j) => <Fragment key={j}>{p.cls ? <span className={p.cls}>{p.text}</span> : p.text}</Fragment>)}
            </span>
          </div>
        ))}
      </pre>
    </div>
  );
}
