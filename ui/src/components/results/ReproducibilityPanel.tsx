/**
 * Reproducibility of the experiment (`GET /results/{id}/reproducibility`): what the run depended on (manifest) and
 * the re-runs of its script in a fresh sandbox, compared metric by metric with the recorded results.
 */

import { useState } from 'react';
import { Badge } from '@/components/common/Badge';
import { useReproduce, useReproducibility } from '@/hooks/useApi';
import { resultsApi } from '@/services/api';
import type { ReproMetricStatus, ReproOverall, Reproduction, ReproManifest } from '@/types/api';
import { VERDICT_LABEL } from './ExperimentPanels';

type Variant = 'green' | 'yellow' | 'red' | 'orange' | 'gray' | 'purple' | 'blue' | 'cyan';

const OVERALL: Record<ReproOverall, { label: string; variant: Variant; text: string }> = {
  identical: { label: 'Reproducido: idéntico', variant: 'green', text: 'La re-ejecución dio exactamente los mismos resultados.' },
  consistent: { label: 'Reproducido: dentro del ruido', variant: 'cyan', text: 'Las diferencias no superan la desviación típica entre semillas de la ejecución original.' },
  different: { label: 'No reproducido', variant: 'red', text: 'Algún resultado cambió más que la variación entre semillas, o falta.' },
  failed: { label: 'La re-ejecución falló', variant: 'red', text: 'El script no terminó en el sandbox nuevo.' },
};

const METRIC_STATUS: Record<ReproMetricStatus, { label: string; cls: string }> = {
  identical: { label: 'idéntica', cls: 'text-cyber-green' },
  within_noise: { label: 'dentro del ruido', cls: 'text-cyber-cyan' },
  different: { label: 'distinta', cls: 'text-cyber-red' },
  missing: { label: 'falta', cls: 'text-cyber-red' },
  new: { label: 'nueva', cls: 'text-gray-400' },
  obsolete: { label: 'obsoleta (no se compara)', cls: 'text-gray-500' },
};

const fmt = (v: number | null | undefined) => (v == null ? '—' : Number(v.toPrecision(5)).toString());
const short = (h?: string | null, n = 12) => (h ? h.slice(0, n) : '—');
const when = (iso: string) => new Date(iso).toLocaleString('es-ES', { dateStyle: 'short', timeStyle: 'short' });
const kb = (b: number) => (b >= 1 << 20 ? `${(b / (1 << 20)).toFixed(1)} MB` : `${(b / 1024).toFixed(1)} KB`);

const Row = ({ label, children }: { label: string; children: React.ReactNode }) => (
  <div className="flex items-baseline justify-between gap-4 py-1 border-b border-dark-primary/30 last:border-0">
    <span className="text-[12px] text-gray-500 shrink-0">{label}</span>
    <span className="text-[12px] text-gray-200 text-right min-w-0 break-words">{children}</span>
  </div>
);

function ManifestSummary({ m, pipelineId }: { m: ReproManifest; pipelineId: string }) {
  const e = m.experiment;
  const env = e.environment;
  const packages = Object.entries(env.packages ?? {}).filter(([, v]) => v);
  const used = m.sandbox.used;
  return (
    <div className="grid gap-x-8 sm:grid-cols-2">
      {m.reconstructed && (
        <p className="sm:col-span-2 text-[12px] text-gray-500 mb-2">
          Esta investigación es anterior al registro de reproducibilidad: el manifiesto se ha reconstruido a partir de los resultados
          guardados, así que no incluye la versión de Kiwis, los modelos, el entorno ni los hashes de los datos de la ejecución original.
        </p>
      )}
      <div>
        <Row label="Kiwis">{m.kiwis.version ?? '—'}{m.kiwis.commit && <span className="terminal-font text-gray-400"> · {short(m.kiwis.commit, 8)}</span>}{m.kiwis.dirty && <span className="text-cyber-yellow"> (con cambios locales)</span>}</Row>
        <Row label="Sandbox">{[used.kind, used.network == null ? null : used.network ? 'con internet' : 'sin internet'].filter(Boolean).join(' · ') || '—'}</Row>
        <Row label="Semillas">{e.seeds.length ? e.seeds.join(', ') : 'una sola ejecución'}</Row>
        <Row label="Script (SHA-256)"><span className="terminal-font" title={e.code_sha256 ?? ''}>{short(e.code_sha256)}</span></Row>
        <Row label="Datos">{e.dataset ?? (e.data_sources[0] || '—')}</Row>
      </div>
      <div>
        <Row label="Python">{env.python ?? '—'}</Row>
        <Row label="Librerías">{packages.length ? packages.map(([k, v]) => `${k} ${v}`).join(' · ') : '—'}</Row>
        {env.image && <Row label="Imagen"><span className="terminal-font" title={env.image}>{short(env.image.split('@')[1]?.replace('sha256:', ''), 12)}</span></Row>}
        <Row label="Ficheros descargados">{e.data_files.length ? `${e.data_files.length} con hash` : 'ninguno guardado en ./data/'}</Row>
        <Row label="Manifiesto"><a className="text-cyber-blue hover:underline" href={resultsApi.artifactUrl(pipelineId, 'manifest.json')}>manifest.json ↓</a></Row>
      </div>
      <details className="sm:col-span-2 mt-2">
        <summary className="text-[11px] text-gray-500 cursor-pointer">{Object.keys(m.models).length > 0 ? 'Modelos por agente' : 'Modelos por agente (no registrados)'}{e.data_files.length > 0 && ' y ficheros de datos'}</summary>
        <div className="grid gap-4 sm:grid-cols-2 mt-2">
          <table className="w-full text-[11px]">
            <tbody>
              {Object.entries(m.models).map(([role, c]) => (
                <tr key={role} className="border-t border-dark-primary/30"><td className="py-1 pr-2 text-gray-400">{role}</td><td className="terminal-font text-gray-300">{c.provider}:{c.model}</td><td className="text-right text-gray-500">t={c.temperature}</td></tr>
              ))}
            </tbody>
          </table>
          {e.data_files.length > 0 && (
            <table className="w-full text-[11px]">
              <tbody>
                {e.data_files.map((f) => (
                  <tr key={f.path} className="border-t border-dark-primary/30"><td className="py-1 pr-2 terminal-font text-gray-300 break-all">{f.path}</td><td className="text-gray-500">{kb(f.bytes)}</td><td className="terminal-font text-gray-500 text-right" title={f.sha256}>{short(f.sha256, 10)}</td></tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </details>
    </div>
  );
}

function ReproductionDetail({ r }: { r: Reproduction }) {
  const o = OVERALL[r.overall];
  const v = r.verdict;
  const verdictChanged = v.original && v.reproduced && v.original !== v.reproduced;
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2 flex-wrap">
        <Badge label={o.label} variant={o.variant} size="md" dot />
        <span className="text-[11px] text-gray-500">{when(r.created_at)} · {r.seconds}s · {r.sandbox.kind}{r.sandbox.network ? ', con internet' : ''}</span>
      </div>
      <p className="text-sm text-gray-300">{o.text}</p>
      {r.metrics.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-[12px]">
            <thead><tr className="text-left text-[10px] text-gray-500 uppercase tracking-wider"><th className="py-1 pr-3">Métrica</th><th className="pr-3 text-right">Original</th><th className="pr-3 text-right">Re-ejecución</th><th className="pr-3 text-right">Diferencia</th><th>Resultado</th></tr></thead>
            <tbody>
              {r.metrics.map((m) => (
                <tr key={m.metric} className="border-t border-dark-primary/40">
                  <td className="py-1.5 pr-3 terminal-font text-gray-300">{m.metric}</td>
                  <td className="pr-3 text-right terminal-font text-gray-400">{fmt(m.original)}</td>
                  <td className="pr-3 text-right terminal-font text-gray-200">{fmt(m.reproduced)}</td>
                  <td className="pr-3 text-right terminal-font text-gray-500">{m.diff == null ? '—' : (m.diff > 0 ? '+' : '') + fmt(m.diff)}{m.std ? <span className="text-gray-600"> (σ {fmt(m.std)})</span> : null}</td>
                  <td className={`text-[11px] ${METRIC_STATUS[m.status].cls}`}>{METRIC_STATUS[m.status].label}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {(r.obsolete_metrics?.length ?? 0) > 0 && (
        <p className="text-[12px] text-gray-400">
          {r.obsolete_metrics!.join(', ')}: las registró una versión anterior de Kiwis (valores sueltos de una sola semilla que el
          parser actual ya no toma de la salida). No se comparan, y el veredicto original se recalcula sin ellas.
        </p>
      )}
      {(v.original || v.reproduced) && (
        <p className={`text-[12px] ${verdictChanged ? 'text-cyber-red' : 'text-gray-400'}`}>
          Veredicto de la hipótesis: {v.original ? VERDICT_LABEL[v.original].label : '—'} → {v.reproduced ? VERDICT_LABEL[v.reproduced].label : '—'}
          {verdictChanged ? ' (cambió)' : ' (igual)'}
        </p>
      )}
      {r.environment_changes.length > 0 && (
        <div className="rounded-lg border border-cyber-yellow/40 bg-cyber-yellow/10 p-3 text-[12px] text-cyber-yellow">
          El entorno es distinto al original: {r.environment_changes.map((c) => `${c.what} ${c.original ?? '—'} → ${c.reproduced ?? '—'}`).join(' · ')}
        </div>
      )}
      {r.data_changes.length > 0 && (
        <div className="rounded-lg border border-cyber-yellow/40 bg-cyber-yellow/10 p-3 text-[12px] text-cyber-yellow">
          Los datos descargados no son los mismos: {r.data_changes.map((c) => `${c.path} (${{ added: 'nuevo', removed: 'ya no está', modified: 'contenido distinto' }[c.change]})`).join(' · ')}
        </div>
      )}
      {r.status !== 'success' && r.stderr && (
        <pre className="terminal-font text-[11px] bg-cyber-red/5 border border-cyber-red/30 rounded-lg p-3 text-gray-300 overflow-x-auto whitespace-pre-wrap max-h-48">{r.stderr}</pre>
      )}
    </div>
  );
}

export function ReproducibilityPanel({ pipelineId }: { pipelineId: string }) {
  const q = useReproducibility(pipelineId);
  const reproduce = useReproduce();
  const [sel, setSel] = useState(0);
  const data = q.data;
  if (!data || (!data.manifest && data.reproductions.length === 0)) return null;
  const running = data.running || reproduce.isPending;
  const shown = data.reproductions[Math.min(sel, data.reproductions.length - 1)];

  return (
    <div className="glass-panel p-5">
      <div className="flex items-center justify-between gap-3 mb-3 flex-wrap">
        <div className="text-[11px] text-cyber-cyan uppercase tracking-wider font-semibold">Reproducibilidad</div>
        <button onClick={() => { setSel(0); reproduce.mutate(pipelineId); }} disabled={!data.canReproduce || running}
          title={data.canReproduce ? 'Ejecuta el mismo script en un sandbox nuevo y compara los resultados' : 'Disponible cuando la investigación ha terminado y tiene un script'}
          className="px-3 py-1.5 rounded-md text-[12px] border border-cyber-blue/60 text-cyber-blue hover:bg-cyber-blue/10 disabled:opacity-40 disabled:cursor-not-allowed">
          {running ? 'Re-ejecutando…' : '↻ Re-ejecutar experimento'}
        </button>
      </div>
      {data.manifest && <ManifestSummary m={data.manifest} pipelineId={pipelineId} />}
      <div className="mt-5">
        {running && <p className="text-[12px] text-gray-400 mb-3">Ejecutando el script en un sandbox nuevo; puede tardar unos minutos.</p>}
        {data.reproductions.length === 0 && !running && (
          <p className="text-[12px] text-gray-500">Aún no se ha re-ejecutado. Re-ejecutar comprueba que el mismo script, con las mismas semillas, vuelve a dar los mismos resultados (también útil tiempo después, para detectar cambios en los datos o las librerías).</p>
        )}
        {data.reproductions.length > 1 && (
          <div className="flex gap-1 flex-wrap mb-3">
            {data.reproductions.map((r, i) => (
              <button key={r.id} onClick={() => setSel(i)}
                className={`px-2 py-0.5 rounded text-[11px] border ${r === shown ? 'border-cyber-blue text-cyber-blue' : 'border-dark-primary/60 text-gray-500 hover:text-gray-300'}`}>
                {when(r.created_at)} · <span className={r.overall === 'identical' || r.overall === 'consistent' ? 'text-cyber-green' : 'text-cyber-red'}>{r.overall === 'identical' || r.overall === 'consistent' ? '✓' : '✗'}</span>
              </button>
            ))}
          </div>
        )}
        {shown && <ReproductionDetail r={shown} />}
      </div>
    </div>
  );
}
