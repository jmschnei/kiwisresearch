import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ErrorBox, Spinner } from '@/components/common/Spinner';
import { usePaperSearch, useSearchSuggestions } from '@/hooks/useApi';

/** `value` once it has stopped changing for `ms`. */
function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function LibraryPage() {
  const navigate = useNavigate();
  const [input, setInput] = useState('');
  const [query, setQuery] = useState('');
  const { data, isFetching, error, refetch } = usePaperSearch(query);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const typed = useDebounced(input.trim(), 450);
  const suggest = useSearchSuggestions(open && typed !== query ? typed : '');
  const suggestions = (open && input.trim() === typed ? suggest.data ?? [] : []).filter((s) => s.title.toLowerCase() !== input.trim().toLowerCase());

  const run = (q: string) => {
    setInput(q);
    setQuery(q.trim());
    setOpen(false);
    setActive(-1);
  };

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    run(active >= 0 && suggestions[active] ? suggestions[active].title : input);
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (!suggestions.length) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive((a) => (a + 1) % suggestions.length); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((a) => (a <= 0 ? suggestions.length - 1 : a - 1)); }
    else if (e.key === 'Escape') { setOpen(false); setActive(-1); }
  };

  return (
    <div className="page-scroll">
      <div className="max-w-4xl mx-auto px-6 py-8 space-y-6">
        <div>
          <h1 className="text-2xl font-bold text-gray-100">Biblioteca</h1>
          <p className="text-sm text-gray-500">Explora la literatura en arXiv antes de lanzar una investigación.</p>
        </div>

        <form onSubmit={submit} className="flex gap-3">
          <div className="relative flex-1">
            <input value={input} aria-label="Buscar artículos" autoComplete="off" role="combobox" aria-expanded={suggestions.length > 0}
              aria-controls="library-suggestions"
              onChange={(e) => { setInput(e.target.value); setOpen(true); setActive(-1); }}
              onFocus={() => setOpen(true)} onBlur={() => setTimeout(() => setOpen(false), 150)} onKeyDown={onKeyDown}
              placeholder="Buscar artículos (p. ej. graph neural networks molecules)…" className="form-field-input w-full" />
            {open && typed.length >= 3 && input.trim() === typed && (suggest.isFetching || suggestions.length > 0) && (
              <ul id="library-suggestions" role="listbox"
                className="absolute z-20 left-0 right-0 mt-1 glass-panel !bg-dark-secondary border border-dark-primary/60 rounded-lg overflow-hidden shadow-xl">
                {suggest.isFetching && suggestions.length === 0 && <li className="px-3 py-2 text-[12px] text-gray-500">Buscando sugerencias en arXiv…</li>}
                {suggestions.map((s, i) => (
                  <li key={s.url || s.title} role="option" aria-selected={i === active}
                    onMouseDown={(e) => { e.preventDefault(); run(s.title); }} onMouseEnter={() => setActive(i)}
                    className={`px-3 py-2 text-[13px] cursor-pointer flex items-baseline gap-2 ${i === active ? 'bg-cyber-blue/15 text-gray-100' : 'text-gray-300'}`}>
                    <span className="truncate">{s.title}</span>
                    {s.year && <span className="text-[11px] text-gray-500 shrink-0">{s.year}</span>}
                  </li>
                ))}
              </ul>
            )}
          </div>
          <button type="submit" className="btn-primary shrink-0" disabled={!input.trim()}>Buscar</button>
        </form>

        {isFetching && <Spinner label="Buscando en arXiv…" />}
        {error && <ErrorBox message={(error as Error).message} onRetry={() => refetch()} />}
        {!query && !isFetching && <p className="text-center text-gray-600 py-12">Escribe una consulta para empezar.</p>}
        {data && data.length === 0 && !isFetching && <p className="text-center text-gray-600 py-12">Sin resultados para «{query}».</p>}

        <div className="space-y-3">
          {data?.map((p) => (
            <article key={p.id} className="metric-card !p-5">
              <h2 className="text-sm font-semibold text-gray-100">{p.title}</h2>
              <div className="text-[11px] text-gray-500 mt-1">
                {p.authors?.join(', ')} {p.year ? `· ${p.year}` : ''} · {p.source}
              </div>
              {p.summary && <p className="text-[12px] text-gray-400 mt-2 line-clamp-4">{p.summary}</p>}
              <div className="flex items-center gap-4 mt-3 text-xs">
                {p.id.startsWith('arxiv:') && (
                  <a href={`https://arxiv.org/abs/${p.id.slice(6)}`} target="_blank" rel="noreferrer" className="text-cyber-blue hover:underline">Ver en arXiv ↗</a>
                )}
                <button onClick={() => navigate('/', { state: { topic: p.title } })} className="text-cyber-purple hover:underline">
                  🚀 Investigar este tema
                </button>
              </div>
            </article>
          ))}
        </div>
      </div>
    </div>
  );
}
