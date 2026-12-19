export function KpiCard({ label, value, detail, accent }) {
  const valueColor = accent === 'green'
    ? 'text-emerald-800'
    : accent === 'amber'
      ? 'text-amber-800'
      : 'text-slate-900';
  return (
    <div className="metric-card">
      <p className="eyebrow">{label}</p>
      <p className={`mt-2 text-3xl font-semibold tracking-tight ${valueColor}`}>{value}</p>
      <p className="mt-1 text-xs text-slate-500">{detail}</p>
    </div>
  );
}

export function StatusPill({ status }) {
  const normalized = (status || 'unknown').toLowerCase();
  const color = ['running', 'available'].includes(normalized)
    ? 'status-pill-active'
    : normalized === 'stopped'
      ? 'status-pill-sleeping'
      : 'status-pill-other';
  return <span className={`status-pill ${color}`}>{status || 'Unknown'}</span>;
}
