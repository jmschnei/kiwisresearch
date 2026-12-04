import { useState } from 'react';
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { useCostHistory } from '@/hooks/useApi';
import { formatTokens, formatUsd } from '@/lib/format';

const RANGES = [7, 30, 90] as const;

type Point = { date: string; label: string; cost: number; tokens: number; pipelines: number };

/** Estimated cost per day over all research jobs (`GET /costs/history`), with empty days filled in. */
export function CostHistoryChart() {
  const [days, setDays] = useState<(typeof RANGES)[number]>(30);
  const { data, isLoading, error } = useCostHistory(days);

  const byDate = new Map((data ?? []).map((d) => [d.date, d]));
  const today = new Date();
  const points: Point[] = Array.from({ length: days }, (_, i) => {
    const d = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() - (days - 1 - i)));
    const key = d.toISOString().slice(0, 10);
    const row = byDate.get(key);
    return {
      date: key,
      label: d.toLocaleDateString('es-ES', { day: 'numeric', month: 'short', timeZone: 'UTC' }),
      cost: row ? Number(row.costUsd) : 0,
      tokens: row?.tokens ?? 0,
      pipelines: row?.pipelines ?? 0,
    };
  });
  const total = points.reduce((s, p) => s + p.cost, 0);

  return (
    <div className="glass-panel p-5">
      <div className="flex items-center justify-between gap-3 flex-wrap mb-3">
        <div>
          <div className="text-[11px] text-cyber-cyan uppercase tracking-wider font-semibold">Coste por día (estimado)</div>
          <div className="text-[11px] text-gray-500 mt-0.5">{formatUsd(total)} en los últimos {days} días</div>
        </div>
        <div className="flex gap-1">
          {RANGES.map((r) => (
            <button key={r} onClick={() => setDays(r)}
              className={`px-2 py-0.5 rounded text-[11px] border ${r === days ? 'border-cyber-blue text-cyber-blue' : 'border-dark-primary/60 text-gray-500 hover:text-gray-300'}`}>
              {r} días
            </button>
          ))}
        </div>
      </div>
      {isLoading && <div className="h-40 flex items-center justify-center text-[12px] text-gray-600">Cargando…</div>}
      {error && <div className="text-[12px] text-cyber-red">{(error as Error).message}</div>}
      {data && (
        <div className="h-40">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={points} margin={{ left: 0, right: 8, top: 4 }}>
              <CartesianGrid stroke="#1e2940" vertical={false} />
              <XAxis dataKey="label" stroke="#6b7280" fontSize={10} interval="preserveStartEnd" minTickGap={16} />
              <YAxis stroke="#6b7280" fontSize={10} width={48} tickFormatter={(v: number) => `$${v.toFixed(v < 1 ? 2 : 0)}`} />
              <Tooltip
                cursor={{ fill: 'rgba(255,255,255,0.04)' }}
                contentStyle={{ background: '#111827', border: '1px solid #1e2940', borderRadius: 8, fontSize: 12 }}
                formatter={(_v, _n, item) => {
                  const p = item.payload as Point;
                  return [`${formatUsd(p.cost)} · ${formatTokens(p.tokens)} tok · ${p.pipelines} investigación(es)`, 'Coste'];
                }}
                labelFormatter={(_l, items) => (items?.[0]?.payload as Point | undefined)?.date ?? ''}
              />
              <Bar dataKey="cost" fill="#eab308" radius={[3, 3, 0, 0]} minPointSize={0} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}
