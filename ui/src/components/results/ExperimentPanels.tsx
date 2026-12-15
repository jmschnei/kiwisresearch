/**
 * Readable views of the experiment report (`GET /results/{id}/experiment`): hypothesis verdict, metric table and
 * per-seed chart, data used, quality warnings, analysis, every script run with its errors, and the automatic
 * corrections applied to the analysis and the paper.
 */

import { useMemo, useState } from 'react';
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { Badge } from '@/components/common/Badge';
import { CodeBlock, errorLines } from '@/components/common/CodeBlock';
import type { Correction, ExperimentReport, ExperimentWarningCode, HypothesisVerdict } from '@/types/api';

type Variant = 'green' | 'yellow' | 'red' | 'orange' | 'gray' | 'purple' | 'blue' | 'cyan';

export const VERDICT_LABEL: Record<HypothesisVerdict, { label: string; variant: Variant; text: string }> = {
  supported: { label: 'Hipótesis apoyada', variant: 'green', text: 'El método propuesto es mejor que el mejor baseline en todas las métricas comparadas.' },
  not_significant: { label: 'Hipótesis no significativa', variant: 'yellow', text: 'El método propuesto es mejor de media, pero la diferencia no es significativa entre semillas (p ≥ 0,05).' },
  not_supported: { label: 'Hipótesis no apoyada', variant: 'red', text: 'El método propuesto no supera al baseline.' },
  mixed: { label: 'Hipótesis apoyada en parte', variant: 'orange', text: 'Mejor en unas métricas y no en otras: la hipótesis solo se apoya en parte.' },
  inconclusive: { label: 'Hipótesis no concluyente', variant: 'gray', text: 'El método propuesto y el baseline obtuvieron el mismo resultado.' },
  untested: { label: 'Hipótesis sin probar', variant: 'red', text: 'El experimento no produjo resultados, así que la hipótesis no se pudo contrastar.' },
  undetermined: { label: 'Veredicto indeterminado', variant: 'gray', text: 'No se pudo identificar qué métricas son las del método propuesto y cuáles las del baseline.' },
};

const WARNING_TEXT: Record<ExperimentWarningCode, { title: string; text: string; severe?: boolean }> = {
  failed: { title: 'El experimento falló', text: 'El último script terminó con error y no hay métricas.', severe: true },
  synthetic: { title: 'Datos sintéticos', text: 'El experimento usó datos generados, no un dataset real: los resultados no muestran el rendimiento en el mundo real.', severe: true },
  no_source: { title: 'Fuente de datos desconocida', text: 'El script no indicó qué datos usó (sin línea DATA_SOURCE) y no se pudo deducir de las columnas.' },
  single_run: { title: 'Una sola ejecución', text: 'Sin repeticiones con semillas: no hay varianza ni test de significación.' },
  identical_seeds: { title: 'Semillas idénticas', text: 'Todas las semillas dieron exactamente el mismo resultado: la semilla no llega a la partición ni a los modelos, así que equivale a una sola ejecución.', severe: true },
  identical_methods: { title: 'Métodos idénticos', text: 'Todos los métodos obtuvieron exactamente los mismos valores: el experimento no los distingue.', severe: true },
  proposed_copies: { title: 'El método propuesto copia a un baseline', text: 'El método propuesto obtuvo exactamente los mismos resultados que otro método.', severe: true },
  implausible: { title: 'Métrica implausible', text: 'Un valor apunta a un error en el código más que a un resultado.', severe: true },
  kept_earlier_run: { title: 'Se conservó una ejecución anterior', text: 'Un intento posterior de mejora falló; los resultados son los del último script que funcionó.' },
  constant_method: { title: 'Método constante entre semillas', text: 'Un método dio exactamente el mismo valor en todas las semillas mientras los demás varían: ignora la semilla o predice siempre la misma clase.', severe: true },
  majority_average: { title: 'Promedio dominado por la clase mayoritaria', text: "El script promedia F1/precisión/recall con 'weighted' o 'micro': con datos desbalanceados un modelo que nunca acierta la clase positiva obtiene un valor alto.", severe: true },
  method_mismatch: { title: 'El artículo describe otro modelo', text: 'El artículo atribuye al experimento modelos que el código no usa (normalmente los del plan, no los que se ejecutaron).', severe: true },
};

const ROLE: Record<string, { label: string; variant: Variant; border: string }> = {
  proposed: { label: 'propuesto', variant: 'purple', border: 'border-l-cyber-purple' },
  baseline: { label: 'baseline', variant: 'blue', border: 'border-l-cyber-blue' },
  ablation: { label: 'ablación', variant: 'gray', border: 'border-l-gray-600' },
  other: { label: '—', variant: 'gray', border: 'border-l-transparent' },
};

const fmt = (v: number | null | undefined, digits = 4) => (v == null ? '—' : Number(v.toPrecision(digits)).toString());
const fmtP = (p: number) => (p < 0.001 ? '< 0,001' : p.toFixed(3).replace('.', ','));
const text = (v: unknown) => (typeof v === 'string' ? v : JSON.stringify(v));

const Panel = ({ title, children, right }: { title: string; children: React.ReactNode; right?: React.ReactNode }) => (
  <div className="glass-panel p-5">
    <div className="flex items-center justify-between gap-3 mb-3">
      <div className="text-[11px] text-cyber-cyan uppercase tracking-wider font-semibold">{title}</div>
      {right}
    </div>
    {children}
  </div>
);

// ─────────────────────────────────────────────── verdict

export function VerdictBadge({ verdict, size = 'md' }: { verdict: HypothesisVerdict; size?: 'sm' | 'md' }) {
  const v = VERDICT_LABEL[verdict];
  return <Badge label={v.label} variant={v.variant} size={size} dot />;
}

export function VerdictPanel({ report }: { report: ExperimentReport }) {
  const v = report.verdict;
  if (!v) return <Panel title="Veredicto de la hipótesis"><p className="text-sm text-gray-500">El experimento todavía no se ha ejecutado.</p></Panel>;
  const info = VERDICT_LABEL[v.verdict];
  const outcomeText = (o: string) => ({ better: 'mejor', worse: 'peor', tie: 'empate', better_ns: 'mejor (no significativo)', worse_ns: 'peor (no significativo)' })[o] ?? o;
  return (
    <Panel title="Veredicto de la hipótesis" right={<VerdictBadge verdict={v.verdict} />}>
      <p className="text-sm text-gray-300">{info.text}</p>
      {v.verdict === 'supported' && !v.significanceTested && (
        <p className="text-[12px] text-cyber-yellow mt-1">Sin test de significación (una sola ejecución o semillas idénticas).</p>
      )}
      {v.comparisons.length > 0 && (
        <div className="grid gap-3 mt-4 sm:grid-cols-2">
          {v.comparisons.map((c) => (
            <div key={c.kind} className="rounded-lg border border-dark-primary/40 bg-dark-primary/30 p-3">
              <div className="flex items-center justify-between">
                <span className="text-sm font-semibold text-gray-200">{c.kind} <span className="text-[11px] font-normal text-gray-500">({c.lowerIsBetter ? 'menor' : 'mayor'} es mejor)</span></span>
                <span className={`text-[11px] font-semibold ${c.outcome === 'better' ? 'text-cyber-green' : c.outcome.startsWith('worse') ? 'text-cyber-red' : 'text-cyber-yellow'}`}>{outcomeText(c.outcome)}</span>
              </div>
              <div className="grid grid-cols-2 gap-2 mt-2 text-[12px]">
                <div><div className="text-gray-500">Propuesto</div><div className="terminal-font text-cyber-purple text-base">{fmt(c.proposedValue)}</div><div className="terminal-font text-[10px] text-gray-600 truncate" title={c.proposed}>{c.proposed}</div></div>
                <div><div className="text-gray-500">Mejor baseline</div><div className="terminal-font text-cyber-blue text-base">{fmt(c.baselineValue)}</div><div className="terminal-font text-[10px] text-gray-600 truncate" title={c.baseline}>{c.baseline}</div></div>
              </div>
              <div className="text-[11px] text-gray-400 mt-2">
                {c.p != null
                  ? <>p = {fmtP(c.p)} (t pareado, {c.n} semillas){c.wins != null && <> · gana en <span className="text-gray-200">{c.wins}/{c.n}</span> semillas</>}</>
                  : <>Sin test de significación ({c.n > 1 ? `${c.n} semillas idénticas` : 'una ejecución'})</>}
              </div>
            </div>
          ))}
        </div>
      )}
      {v.comparisons.length === 0 && v.detail && <p className="text-[12px] text-gray-500 mt-2 terminal-font">{v.detail}</p>}
    </Panel>
  );
}

// ─────────────────────────────────────────────── metrics

const SERIES_COLORS = ['#3b82f6', '#06b6d4', '#f97316', '#10b981', '#eab308', '#ec4899'];

export function MetricsPanel({ report }: { report: ExperimentReport }) {
  const rows = report.metrics;
  const kinds = useMemo(() => [...new Set(rows.map((r) => r.kind).filter(Boolean))] as string[], [rows]);
  const [kind, setKind] = useState<string | null>(null);
  const shownKind = kind ?? kinds[0] ?? null;
  const seeds = report.perSeed;
  const nSeeds = Math.max(1, ...rows.map((r) => r.n));

  if (rows.length === 0) return null;
  const chartRows = rows.filter((r) => r.kind === shownKind && seeds.some((s) => s[r.name] != null));
  let colorIdx = 0;
  const colorOf = Object.fromEntries(chartRows.map((r) => [r.name, r.role === 'proposed' ? '#a855f7' : r.role === 'ablation' ? '#6b7280' : SERIES_COLORS[colorIdx++ % SERIES_COLORS.length]]));

  return (
    <Panel title={nSeeds > 1 ? `Métricas — media ± desviación (${nSeeds} semillas)` : 'Métricas — una ejecución'}>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-[10px] text-gray-500 uppercase tracking-wider">
              <th className="py-2 pl-3 pr-4">Métrica</th><th className="pr-4">Tipo</th><th className="pr-4">Rol</th><th className="pr-4 text-right">{nSeeds > 1 ? 'Media ± desv.' : 'Valor'}</th><th className="text-right">n</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.name} className={`border-t border-dark-primary/40 border-l-2 ${ROLE[r.role].border} ${r.best ? 'bg-cyber-green/5' : ''}`}>
                <td className="py-2 pl-3 pr-4 terminal-font text-[12px] text-gray-200">{r.best && <span className="text-cyber-green mr-1" title="Mejor de su tipo">★</span>}{r.name}</td>
                <td className="pr-4 text-[11px] text-gray-500">{r.kind ? `${r.kind} ${r.lowerIsBetter ? '↓' : '↑'}` : '—'}</td>
                <td className="pr-4"><Badge label={ROLE[r.role].label} variant={ROLE[r.role].variant} /></td>
                <td className={`pr-4 text-right terminal-font text-[12px] ${r.best ? 'text-cyber-green font-semibold' : 'text-gray-300'}`}>
                  {fmt(r.mean)}{r.std != null && nSeeds > 1 && <span className="text-gray-500"> ± {fmt(r.std, 2)}</span>}
                </td>
                <td className="text-right text-[11px] text-gray-500">{r.n}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-[11px] text-gray-600 mt-2">★ mejor valor de su tipo (↓ menor es mejor, ↑ mayor es mejor). Desviación típica muestral calculada a partir de las líneas SEED_RESULTS.</p>

      {seeds.length > 1 && chartRows.length > 0 && (
        <div className="mt-5">
          <div className="flex items-center gap-2 mb-2 flex-wrap">
            <span className="text-[11px] text-gray-500">Por semilla:</span>
            {kinds.map((k) => (
              <button key={k} onClick={() => setKind(k)}
                className={`px-2 py-0.5 rounded text-[11px] border ${k === shownKind ? 'border-cyber-blue text-cyber-blue' : 'border-dark-primary/60 text-gray-500 hover:text-gray-300'}`}>{k}</button>
            ))}
          </div>
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={seeds.map((s, i) => ({ seed: `Semilla ${i}`, ...s }))} margin={{ left: 0, right: 20, top: 10 }}>
                <CartesianGrid stroke="#1e2940" vertical={false} />
                <XAxis dataKey="seed" stroke="#9ca3af" fontSize={11} />
                <YAxis stroke="#6b7280" fontSize={11} width={52} domain={['auto', 'auto']} tickFormatter={(v: number) => fmt(v, 3)} />
                <Tooltip contentStyle={{ background: '#111827', border: '1px solid #1e2940', borderRadius: 8, fontSize: 12 }} formatter={(v: number) => fmt(v)} />
                <Legend wrapperStyle={{ fontSize: 11 }} />
                {/* Seeds are separate runs, not a series: points only, no line between them. Each method's ring is smaller
                    than the previous one's, so methods with the same value show as concentric rings instead of hiding each other. */}
                {chartRows.map((r, i) => (
                  <Line key={r.name} dataKey={r.name} stroke={colorOf[r.name]} strokeWidth={0} legendType="circle" isAnimationActive={false}
                    dot={{ r: Math.max(3, 9 - 3 * i), stroke: colorOf[r.name], strokeWidth: 2, fill: i === chartRows.length - 1 ? colorOf[r.name] : 'none' }}
                    activeDot={{ r: Math.max(4, 10 - 3 * i), fill: colorOf[r.name] }} />
                ))}
              </LineChart>
            </ResponsiveContainer>
          </div>
          <p className="text-[11px] text-gray-600 mt-1">Cada punto es una ejecución con esa semilla. Los anillos concéntricos indican métodos con el mismo valor.</p>
        </div>
      )}
    </Panel>
  );
}

// ─────────────────────────────────────────────── data

export function DataPanel({ report }: { report: ExperimentReport }) {
  const d = report.data;
  if (!report.status) return null;
  return (
    <Panel title="Datos usados" right={d.network != null && <Badge label={d.network ? 'Con internet' : 'Sin internet'} variant={d.network ? 'cyan' : 'gray'} />}>
      <div className="text-sm text-gray-200">
        {d.used ? <span className={d.synthetic ? 'text-cyber-yellow' : 'text-gray-100 font-semibold'}>{d.synthetic ? 'Datos sintéticos' : d.used}</span>
          : <span className="text-gray-500">Fuente no indicada por el script</span>}
      </div>
      {d.sources.length > 0 && (
        <ul className="mt-1 space-y-0.5">
          {d.sources.map((s, i) => <li key={i} className="terminal-font text-[11px] text-gray-500 break-all">DATA_SOURCE: {s}</li>)}
        </ul>
      )}
      {d.inferred && <p className="text-[12px] text-gray-400 mt-2">El script no imprimió DATA_SOURCE; la fuente se dedujo de los nombres de columna que imprimió, comparándolos con los datasets verificados.</p>}
      {d.mismatch && (
        <div className="mt-3 rounded-lg border border-cyber-yellow/40 bg-cyber-yellow/10 p-3 text-[12px] text-cyber-yellow">
          La hipótesis nombraba «{d.mismatch.named}», pero el experimento usó {d.mismatch.used === 'synthetic data' ? 'datos sintéticos' : `«${d.mismatch.used}»`}. El artículo se corrigió para nombrar los datos realmente usados.
        </div>
      )}
      {d.candidates.length > 0 && (
        <div className="mt-4">
          <div className="text-[11px] text-gray-500 mb-1.5">
            Datasets verificados ofrecidos al ingeniero{d.searchNames.length > 0 && <> (búsqueda: {d.searchNames.join(', ')})</>}
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-[12px]">
              <thead><tr className="text-left text-[10px] text-gray-500 uppercase tracking-wider"><th className="py-1 pr-3">Dataset</th><th className="pr-3">Catálogo</th><th className="pr-3 text-right">Filas</th><th className="pr-3 text-right">Columnas</th><th /></tr></thead>
              <tbody>
                {d.candidates.map((c) => {
                  const chosen = !!d.chosen && c.name === d.chosen;
                  return (
                    <tr key={c.name + c.url} className="border-t border-dark-primary/40">
                      <td className={`py-1.5 pr-3 terminal-font ${chosen ? 'text-cyber-green' : 'text-gray-300'}`}>{chosen && '✓ '}{c.name}</td>
                      <td className="pr-3 text-gray-500">{c.source}</td>
                      <td className="pr-3 text-right text-gray-400">{c.rows?.toLocaleString('es-ES') ?? '—'}</td>
                      <td className="pr-3 text-right text-gray-400">{c.columns}</td>
                      <td>{c.url && <a href={c.url} target="_blank" rel="noreferrer" className="text-cyber-blue hover:underline">↗</a>}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {d.network && d.candidates.length === 0 && <p className="text-[12px] text-gray-500 mt-3">No se ofrecieron datasets verificados (búsqueda desactivada o sin resultados).</p>}
    </Panel>
  );
}

// ─────────────────────────────────────────────── warnings

export function WarningsPanel({ report }: { report: ExperimentReport }) {
  if (report.warnings.length === 0) {
    return report.verdict && report.verdict.verdict !== 'untested'
      ? <div className="glass-panel px-5 py-3 text-[12px] text-cyber-green">✓ Sin avisos de calidad: datos reales, varias semillas que varían y métodos distintos.</div>
      : null;
  }
  return (
    <Panel title={`Avisos de calidad del experimento (${report.warnings.length})`}>
      <ul className="space-y-2">
        {report.warnings.map((w, i) => {
          const t = WARNING_TEXT[w.code] ?? { title: w.code, text: '' };
          return (
            <li key={i} className={`rounded-lg border p-3 text-[12px] ${t.severe ? 'border-cyber-red/40 bg-cyber-red/10' : 'border-cyber-yellow/40 bg-cyber-yellow/10'}`}>
              <div className={`font-semibold ${t.severe ? 'text-cyber-red' : 'text-cyber-yellow'}`}>⚠ {t.title}</div>
              <div className="text-gray-300 mt-0.5">{t.text}</div>
              {w.detail && <div className="terminal-font text-[11px] text-gray-400 mt-1 break-words">{w.code === 'identical_seeds' ? `${w.detail} semillas` : w.detail}</div>}
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

// ─────────────────────────────────────────────── analysis

export function AnalysisPanel({ report }: { report: ExperimentReport }) {
  const a = report.analysis;
  const groups = [
    { title: 'Conclusiones', items: a.conclusions, color: 'text-gray-300' },
    { title: 'Limitaciones', items: a.limitations, color: 'text-cyber-yellow' },
    { title: 'Recomendaciones', items: a.recommendations, color: 'text-gray-400' },
  ].filter((g) => g.items.length > 0);
  if (groups.length === 0) return null;
  return (
    <Panel title="Análisis">
      <div className="space-y-4">
        {groups.map((g) => (
          <div key={g.title}>
            <div className="text-[11px] text-gray-500 uppercase tracking-wider mb-1">{g.title}</div>
            <ul className={`list-disc pl-5 space-y-1 text-sm ${g.color}`}>{g.items.map((it, i) => <li key={i}>{text(it)}</li>)}</ul>
          </div>
        ))}
      </div>
    </Panel>
  );
}

// ─────────────────────────────────────────────── runs (code + errors)

const RUN_STATUS: Record<string, { label: string; variant: Variant }> = {
  success: { label: 'OK', variant: 'green' },
  completed_after_debug: { label: 'OK', variant: 'green' },
  failed: { label: 'Error', variant: 'red' },
  timeout: { label: 'Tiempo agotado', variant: 'red' },
  error: { label: 'Error', variant: 'red' },
};

export function AttemptsPanel({ report }: { report: ExperimentReport }) {
  const attempts = report.attempts;
  const usedIdx = Math.max(0, attempts.findIndex((a) => a.used));
  const [sel, setSel] = useState<number | null>(null);
  if (attempts.length === 0) return null;
  const a = attempts[sel ?? usedIdx] ?? attempts[0];
  const st = RUN_STATUS[a.status] ?? { label: a.status, variant: 'gray' as Variant };

  return (
    <Panel title={`Código del experimento — ${attempts.length} ejecución(es)`}>
      <div className="flex gap-1 flex-wrap mb-3">
        {attempts.map((x, i) => {
          const s = RUN_STATUS[x.status];
          return (
            <button key={x.attempt} onClick={() => setSel(i)}
              className={`px-2.5 py-1 rounded-md text-[11px] border flex items-center gap-1.5 ${x === a ? 'border-cyber-blue text-cyber-blue bg-cyber-blue/10' : 'border-dark-primary/60 text-gray-400 hover:text-gray-200'}`}>
              <span className={`w-1.5 h-1.5 rounded-full ${s?.variant === 'green' ? 'bg-cyber-green' : s?.variant === 'red' ? 'bg-cyber-red' : 'bg-gray-500'}`} />
              Intento {x.attempt}{x.used && ' ✓'}
            </button>
          );
        })}
      </div>
      <div className="flex items-center gap-2 flex-wrap mb-3 text-[11px] text-gray-500">
        <Badge label={st.label} variant={st.variant} dot />
        {a.used && <Badge label="Resultados de esta ejecución" variant="green" />}
        {a.seconds != null && <span>{a.seconds}s</span>}
      </div>
      {a.stderr && (
        <details open={RUN_STATUS[a.status]?.variant !== 'green'} className="mb-3">
          <summary className="text-[11px] text-cyber-red cursor-pointer">Error</summary>
          <pre className="terminal-font text-[11px] bg-cyber-red/5 border border-cyber-red/30 rounded-lg p-3 mt-1 text-gray-300 overflow-x-auto whitespace-pre-wrap max-h-56">{a.stderr}</pre>
        </details>
      )}
      {a.problem && (
        <details open className="mb-3">
          <summary className="text-[11px] text-cyber-yellow cursor-pointer">Problema enviado al depurador → intento {a.attempt + 1}</summary>
          <pre className="terminal-font text-[11px] bg-cyber-yellow/5 border border-cyber-yellow/30 rounded-lg p-3 mt-1 text-gray-300 overflow-x-auto whitespace-pre-wrap max-h-56">{a.problem}</pre>
        </details>
      )}
      <CodeBlock code={a.code} marked={errorLines(a.stderr)} />
      {a.stdout && (
        <details className="mt-3">
          <summary className="text-[11px] text-gray-500 cursor-pointer">Salida del script (final)</summary>
          <pre className="terminal-font text-[11px] bg-dark-primary/60 rounded-lg p-3 mt-1 text-gray-400 overflow-x-auto whitespace-pre-wrap max-h-56">{a.stdout}</pre>
        </details>
      )}
    </Panel>
  );
}

// ─────────────────────────────────────────────── corrections

const SECTION = (s?: string) => (s ? s.replace(/_/g, ' ') : '');

function CorrectionItem({ c, note }: { c: Correction; note?: string }) {
  return (
    <li className="rounded-lg border border-dark-primary/40 bg-dark-primary/30 p-3 text-[12px]">
      {(c.section || note) && <div className="text-[10px] uppercase tracking-wider text-gray-500 mb-1">{SECTION(c.section)}{c.section && note && ' · '}{note}</div>}
      {c.before && <div className="text-cyber-red/90"><span className="select-none text-gray-600 mr-1">antes</span><span className="line-through decoration-cyber-red/50">{c.before}</span></div>}
      <div className="text-cyber-green mt-0.5"><span className="select-none text-gray-600 mr-1">ahora</span>{c.after || <em className="text-gray-500">(eliminado)</em>}</div>
    </li>
  );
}

export function correctionCount(report: ExperimentReport) {
  const c = report.corrections;
  return c.conclusions.length + c.hypothesisClaims.length + c.datasetNames.length + c.citations.length;
}

export function CorrectionsPanel({ report }: { report: ExperimentReport }) {
  const c = report.corrections;
  const groups = [
    { title: 'Afirmaciones sobre la hipótesis', why: 'El texto presentaba la hipótesis como un resultado aunque el veredicto calculado no la apoya.', items: c.hypothesisClaims.map((x) => ({ c: x })) },
    { title: 'Nombre del dataset', why: 'El texto nombraba el dataset de la hipótesis, que el experimento no usó.', items: c.datasetNames.map((x) => ({ c: x, note: `${x.count ?? 1} mención(es)` })) },
    { title: 'Conclusiones del analista', why: 'La conclusión afirmaba lo contrario de los números que ella misma citaba.', items: c.conclusions.map((x) => ({ c: x })) },
    { title: 'Frases con citas inventadas', why: 'Se eliminó una cita a una referencia que no existe y se reescribió la frase.', items: c.citations.map((x) => ({ c: x, note: x.removed?.length ? `cita eliminada: ${x.removed.join(', ')}` : undefined })) },
  ].filter((g) => g.items.length > 0);

  return (
    <Panel title={`Correcciones automáticas aplicadas (${correctionCount(report)})`}>
      {groups.length === 0 ? (
        <p className="text-sm text-gray-500">No hizo falta ninguna corrección automática: el texto concuerda con los resultados calculados.</p>
      ) : (
        <div className="space-y-5">
          {groups.map((g) => (
            <div key={g.title}>
              <div className="text-sm font-semibold text-gray-200">{g.title} <span className="text-gray-500 font-normal">({g.items.length})</span></div>
              <p className="text-[11px] text-gray-500 mb-2">{g.why}</p>
              <ul className="space-y-2">{g.items.map((x, i) => <CorrectionItem key={i} {...x} />)}</ul>
            </div>
          ))}
        </div>
      )}
    </Panel>
  );
}
