import { useCallback, useEffect, useRef, useState } from 'react';
import { KpiCard, StatusPill } from './components.jsx';

const API_ROOT = '/api';
let apiToken = '';
const WEEKDAYS = [
  { value: 0, label: 'Mon' },
  { value: 1, label: 'Tue' },
  { value: 2, label: 'Wed' },
  { value: 3, label: 'Thu' },
  { value: 4, label: 'Fri' },
  { value: 5, label: 'Sat' },
  { value: 6, label: 'Sun' },
];

const DEFAULT_SCHEDULE = {
  id: null,
  name: 'Weekday development hours',
  timezone: 'Asia/Kolkata',
  active_start: '09:00',
  active_end: '19:00',
  weekdays: [0, 1, 2, 3, 4],
  is_enabled: true,
};

async function request(path, options = {}) {
  const response = await fetch(`${API_ROOT}${path}`, {
    ...options,
    headers: {
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...(apiToken ? { Authorization: `Bearer ${apiToken}` } : {}),
      ...options.headers,
    },
  });
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = payload?.detail;
    const error = new Error(typeof detail === 'string' ? detail : `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return payload;
}

async function loadResources() {
  const resources = [];
  const pageSize = 500;
  for (let offset = 0; ; offset += pageSize) {
    const page = await request(`/resources?limit=${pageSize}&offset=${offset}`);
    resources.push(...page);
    if (page.length < pageSize) return resources;
  }
}

function formatMoney(amount, currency) {
  return new Intl.NumberFormat(currency === 'INR' ? 'en-IN' : 'en-US', {
    style: 'currency',
    currency,
    maximumFractionDigits: 2,
  }).format(amount || 0);
}

function resourceIsActive(resource) {
  return ['running', 'available'].includes((resource.status || '').toLowerCase());
}

function resourceIsSleeping(resource) {
  return ['stopped', 'stopping'].includes((resource.status || '').toLowerCase());
}

function resourceReason(resource, skipped) {
  const reported = skipped.find((item) => item.resource_id === resource.resource_id);
  if (reported?.reason) return reported.reason;
  const status = (resource.status || '').toLowerCase();
  const tags = resource.tags || {};
  if (tags.read_replicas?.length) return 'This RDS instance has read replicas and cannot be stopped safely.';
  if (tags.read_replica_source) return 'This RDS instance is a read replica managed by its source.';
  if (['backing-up', 'modifying'].includes(status)) {
    return `This RDS instance is ${status}; AWS will not allow a safe stop right now.`;
  }
  return '';
}

function actionLabel(action) {
  return (action || 'event').replaceAll('_', ' ');
}

export default function App() {
  const [resources, setResources] = useState([]);
  const [schedules, setSchedules] = useState([]);
  const [auditLogs, setAuditLogs] = useState([]);
  const [savings, setSavings] = useState({
    hours_saved: 0,
    estimated_savings_usd: 0,
    estimated_savings_inr: 0,
  });
  const [scheduleForm, setScheduleForm] = useState(DEFAULT_SCHEDULE);
  const [reconcileResult, setReconcileResult] = useState(null);
  const [busyResource, setBusyResource] = useState('');
  const [loading, setLoading] = useState(true);
  const [savingSchedule, setSavingSchedule] = useState(false);
  const [reconciling, setReconciling] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [authRequired, setAuthRequired] = useState(false);
  const [tokenInput, setTokenInput] = useState('');
  const [tokenActive, setTokenActive] = useState(false);
  const scheduleInitialized = useRef(false);
  const demoMode = import.meta.env.VITE_STAGEGUARD_DEMO_MODE === 'true';

  const loadDashboard = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const [resourceData, scheduleData, auditData, savingsData] = await Promise.all([
        loadResources(),
        request('/schedules'),
        request('/audit-logs?limit=12'),
        request('/savings/summary'),
      ]);
      setResources(resourceData);
      setSchedules(scheduleData);
      setAuditLogs(auditData);
      setSavings(savingsData);
      setError('');
      setAuthRequired(false);
    } catch (loadError) {
      if (loadError.status === 401) setAuthRequired(true);
      setError(loadError.message || 'Could not load the StageGuard API.');
    } finally {
      if (!quiet) setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDashboard();
    const timer = window.setInterval(() => loadDashboard(true), 30_000);
    return () => window.clearInterval(timer);
  }, [loadDashboard]);

  useEffect(() => {
    if (scheduleInitialized.current || schedules.length === 0) return;
    const current = schedules[0];
    setScheduleForm({
      id: current.id,
      name: current.name,
      timezone: current.timezone,
      active_start: (current.active_start || '09:00').slice(0, 5),
      active_end: (current.active_end || '19:00').slice(0, 5),
      weekdays: current.weekdays || [0, 1, 2, 3, 4],
      is_enabled: current.is_enabled,
    });
    scheduleInitialized.current = true;
  }, [schedules]);

  const handleWake = async (resource) => {
    setBusyResource(resource.id);
    setNotice('');
    try {
      await request(`/resources/${resource.id}/wake`, { method: 'POST' });
      setNotice(`${resource.name || resource.resource_id} will stay awake for two hours.`);
      await loadDashboard(true);
    } catch (wakeError) {
      setError(wakeError.message || 'Could not wake this resource.');
    } finally {
      setBusyResource('');
    }
  };

  const runDryRun = async () => {
    setReconciling(true);
    setNotice('');
    try {
      const result = await request('/reconcile?dry_run=true', { method: 'POST' });
      setReconcileResult(result);
      setNotice(`Dry run complete: ${result.actions.length} planned action(s), no AWS changes made.`);
      await loadDashboard(true);
    } catch (runError) {
      setError(runError.message || 'Could not run reconciliation.');
    } finally {
      setReconciling(false);
    }
  };

  const saveSchedule = async (event) => {
    event.preventDefault();
    setSavingSchedule(true);
    setError('');
    setNotice('');
    const cronWeekdays = scheduleForm.weekdays.length === 7
      ? '*'
      : scheduleForm.weekdays.map((day) => (day + 1) % 7).join(',');
    const [hour, minute] = scheduleForm.active_start.split(':');
    const payload = {
      name: scheduleForm.name,
      cron_expression: `${Number(minute)} ${Number(hour)} * * ${cronWeekdays}`,
      timezone: scheduleForm.timezone,
      active_start: scheduleForm.active_start,
      active_end: scheduleForm.active_end,
      weekdays: scheduleForm.weekdays,
      is_enabled: true,
    };
    try {
      const saved = await request(
        scheduleForm.id ? `/schedules/${scheduleForm.id}` : '/schedules',
        {
          method: scheduleForm.id ? 'PUT' : 'POST',
          body: JSON.stringify(payload),
        },
      );
      setScheduleForm({ ...payload, id: saved.id });
      scheduleInitialized.current = true;
      setNotice('Schedule saved. New reconciliations will use these active hours.');
      await loadDashboard(true);
    } catch (saveError) {
      setError(saveError.message || 'Could not save this schedule.');
    } finally {
      setSavingSchedule(false);
    }
  };

  const updateWeekday = (day) => {
    setScheduleForm((current) => {
      const selected = new Set(current.weekdays);
      if (selected.has(day)) selected.delete(day);
      else selected.add(day);
      return { ...current, weekdays: [...selected].sort((a, b) => a - b) };
    });
  };

  const activeCount = resources.filter(resourceIsActive).length;
  const sleepingCount = resources.filter(resourceIsSleeping).length;
  const skips = reconcileResult?.skipped || [];

  const signIn = async (event) => {
    event.preventDefault();
    apiToken = tokenInput.trim();
    setTokenInput('');
    setTokenActive(Boolean(apiToken));
    await loadDashboard();
  };

  const signOut = () => {
    apiToken = '';
    setTokenActive(false);
    setAuthRequired(true);
    setResources([]);
    setSchedules([]);
    setAuditLogs([]);
    setSavings({ hours_saved: 0, estimated_savings_usd: 0, estimated_savings_inr: 0 });
    setReconcileResult(null);
    setError('');
  };

  if (authRequired) {
    return (
      <main className="grid min-h-screen place-items-center bg-[#f5f6f4] px-6 text-slate-800">
        <form className="panel w-full max-w-sm space-y-4 p-6" onSubmit={signIn}>
          <p className="eyebrow">StageGuard</p>
          <h1 className="text-xl font-semibold text-slate-900">Access the control plane</h1>
          <p className="text-sm text-slate-600">Enter your API access token to view and manage resources.</p>
          <label className="field-label">
            API access token
            <input
              className="field-input"
              type="password"
              autoComplete="off"
              required
              value={tokenInput}
              onChange={(event) => setTokenInput(event.target.value)}
            />
          </label>
          {error && <p className="text-sm text-rose-700">{error}</p>}
          <button className="button-primary w-full" type="submit">Continue</button>
        </form>
      </main>
    );
  }

  return (
    <div className="min-h-screen bg-[#f5f6f4] text-slate-800">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-[1440px] items-center justify-between px-6 py-4 lg:px-10">
          <div className="flex items-center gap-3">
            <div className="grid h-10 w-10 place-items-center rounded-lg bg-[#183b35] text-sm font-bold text-white">SG</div>
            <div>
              <p className="text-sm font-semibold tracking-tight text-slate-900">StageGuard</p>
              <p className="text-xs text-slate-500">Development control plane</p>
            </div>
          </div>
          <div className="flex items-center gap-3">
            <span className="hidden text-xs text-slate-500 sm:inline">AWS environment operations</span>
            {tokenActive && <button className="button-secondary" type="button" onClick={signOut}>Sign out</button>}
            <span className={`badge ${demoMode ? 'badge-demo' : 'badge-live'}`}>
              <span className="status-dot" />
              {demoMode ? 'Demo mode' : 'Connected'}
            </span>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1440px] px-6 py-8 lg:px-10 lg:py-10">
        <div className="mb-7 flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
          <div>
            <p className="eyebrow">Overview</p>
            <h1 className="mt-2 text-3xl font-semibold tracking-tight text-slate-900">Environment operations</h1>
            <p className="mt-2 max-w-2xl text-sm text-slate-600">
              Keep development and staging resources available when teams need them, then let them sleep on schedule.
            </p>
          </div>
          <p className="text-xs text-slate-500">Refreshes automatically every 30 seconds</p>
        </div>

        {error && <div className="mb-5 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">{error}</div>}
        {notice && <div className="mb-5 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">{notice}</div>}

        <section aria-label="Key metrics" className="mb-8 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <KpiCard label="Active resources" value={activeCount} detail="Running or available" accent="green" />
          <KpiCard label="Sleeping resources" value={sleepingCount} detail="Stopped or stopping" accent="slate" />
          <KpiCard
            label="Monthly savings"
            value={formatMoney(savings.estimated_savings_inr, 'INR')}
            detail={`${formatMoney(savings.estimated_savings_usd, 'USD')} · ${savings.hours_saved || 0} hours saved`}
            accent="amber"
          />
          <div className="metric-card flex items-center justify-between">
            <div>
              <p className="eyebrow">Control status</p>
              <p className="mt-2 text-lg font-semibold text-slate-900">{loading ? 'Loading' : 'Ready'}</p>
              <p className="mt-1 text-xs text-slate-500">Schedules and audit feed online</p>
            </div>
            <span className="grid h-10 w-10 place-items-center rounded-full bg-emerald-50 text-lg text-emerald-700">✓</span>
          </div>
        </section>

        <section className="panel mb-8 overflow-hidden">
          <div className="flex flex-col justify-between gap-3 border-b border-slate-200 px-5 py-4 sm:flex-row sm:items-center sm:px-6">
            <div>
              <p className="eyebrow">Inventory</p>
              <h2 className="mt-1 text-lg font-semibold text-slate-900">Managed resources</h2>
            </div>
            <span className="text-sm text-slate-500">{resources.length} resources tracked</span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[840px] text-left text-sm">
              <thead className="table-head">
                <tr>
                  <th>Resource</th>
                  <th>Type</th>
                  <th>Environment</th>
                  <th>Region</th>
                  <th>Status</th>
                  <th>Availability</th>
                  <th><span className="sr-only">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {resources.map((resource) => {
                  const reason = resourceReason(resource, skips);
                  const active = resourceIsActive(resource);
                  return (
                    <tr key={resource.id} className="table-row">
                      <td>
                        <p className="font-medium text-slate-900">{resource.name || resource.resource_id}</p>
                        <p className="mt-1 font-mono text-xs text-slate-500">{resource.resource_id}</p>
                      </td>
                      <td className="uppercase text-slate-600">{resource.resource_type}</td>
                      <td className="capitalize text-slate-600">{resource.tags?.Environment || resource.tags?.environment || '—'}</td>
                      <td className="text-slate-600">{resource.region}</td>
                      <td><StatusPill status={resource.status} /></td>
                      <td>
                        <span className={`inline-flex items-center gap-2 text-xs ${active ? 'text-emerald-800' : 'text-slate-600'}`}>
                          <span className={`status-dot ${active ? 'dot-active' : 'dot-sleeping'}`} />
                          {active ? 'Available' : resourceIsSleeping(resource) ? 'Sleeping' : 'Needs review'}
                        </span>
                        {reason && (
                          <button
                            className="ml-2 inline-grid h-5 w-5 place-items-center rounded-full border border-amber-300 text-[11px] font-semibold text-amber-800"
                            type="button"
                            title={reason}
                            aria-label={`Why ${resource.name || resource.resource_id} cannot be reconciled`}
                          >
                            i
                          </button>
                        )}
                      </td>
                      <td className="text-right">
                        <button
                          className="button-wake"
                          type="button"
                          disabled={Boolean(busyResource) || Boolean(reason)}
                          title={reason || 'Keep this resource awake for two hours'}
                          onClick={() => handleWake(resource)}
                        >
                          {busyResource === resource.id ? 'Waking…' : 'Wake (2h)'}
                        </button>
                      </td>
                    </tr>
                  );
                })}
                {!loading && resources.length === 0 && (
                  <tr><td className="px-6 py-12 text-center text-slate-500" colSpan="7">No managed resources found. Enable demo mode or enroll tagged AWS resources.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </section>

        <div className="grid gap-8 xl:grid-cols-[0.9fr_1.1fr]">
          <section className="panel p-5 sm:p-6">
            <div className="mb-5">
              <p className="eyebrow">Policy</p>
              <h2 className="mt-1 text-lg font-semibold text-slate-900">Schedule editor</h2>
              <p className="mt-1 text-sm text-slate-500">Set the hours when managed environments should stay awake.</p>
            </div>
            <form className="space-y-4" onSubmit={saveSchedule}>
              <label className="field-label">
                Schedule name
                <input
                  className="field-input"
                  maxLength="120"
                  required
                  value={scheduleForm.name}
                  onChange={(event) => setScheduleForm({ ...scheduleForm, name: event.target.value })}
                />
              </label>
              <label className="field-label">
                Timezone
                <select
                  className="field-input"
                  value={scheduleForm.timezone}
                  onChange={(event) => setScheduleForm({ ...scheduleForm, timezone: event.target.value })}
                >
                  <option value="Asia/Kolkata">Asia/Kolkata (IST)</option>
                  <option value="UTC">UTC</option>
                  <option value="America/Los_Angeles">America/Los_Angeles</option>
                  <option value="America/New_York">America/New_York</option>
                  <option value="Europe/London">Europe/London</option>
                </select>
              </label>
              <div className="grid grid-cols-2 gap-3">
                <label className="field-label">
                  Active from
                  <input
                    className="field-input"
                    type="time"
                    value={scheduleForm.active_start}
                    onChange={(event) => setScheduleForm({ ...scheduleForm, active_start: event.target.value })}
                  />
                </label>
                <label className="field-label">
                  Active until
                  <input
                    className="field-input"
                    type="time"
                    value={scheduleForm.active_end}
                    onChange={(event) => setScheduleForm({ ...scheduleForm, active_end: event.target.value })}
                  />
                </label>
              </div>
              <fieldset>
                <legend className="field-label mb-2">Active days</legend>
                <div className="flex flex-wrap gap-2">
                  {WEEKDAYS.map((day) => {
                    const selected = scheduleForm.weekdays.includes(day.value);
                    return (
                      <button
                        key={day.value}
                        aria-pressed={selected}
                        className={`day-button ${selected ? 'day-button-selected' : ''}`}
                        onClick={() => updateWeekday(day.value)}
                        type="button"
                      >
                        {day.label}
                      </button>
                    );
                  })}
                </div>
              </fieldset>
              <button className="button-primary w-full" disabled={savingSchedule || scheduleForm.weekdays.length === 0} type="submit">
                {savingSchedule ? 'Saving schedule…' : scheduleForm.id ? 'Save schedule' : 'Create schedule'}
              </button>
            </form>
            {schedules.length > 0 && (
              <p className="mt-4 border-t border-slate-100 pt-3 text-xs text-slate-500">
                {schedules.length} saved schedule{schedules.length === 1 ? '' : 's'} · the most recently updated enabled schedule is used by reconciliation.
              </p>
            )}
          </section>

          <section className="panel">
            <div className="flex flex-col justify-between gap-3 border-b border-slate-200 px-5 py-4 sm:flex-row sm:items-center sm:px-6">
              <div>
                <div className="flex items-center gap-2">
                  <p className="eyebrow">Activity</p>
                  <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-emerald-700"><span className="status-dot dot-active" />Live</span>
                </div>
                <h2 className="mt-1 text-lg font-semibold text-slate-900">Audit log</h2>
              </div>
              <button className="button-secondary" disabled={reconciling} onClick={runDryRun} type="button">
                {reconciling ? 'Checking…' : 'Run reconcile (dry run)'}
              </button>
            </div>
            {reconcileResult && (
              <div className="border-b border-slate-200 bg-slate-50 px-5 py-3 text-xs text-slate-600 sm:px-6">
                Dry run: {reconcileResult.actions.length} planned · {reconcileResult.skipped.length} skipped · {reconcileResult.errors.length} errors
              </div>
            )}
            <ol className="divide-y divide-slate-100 px-5 sm:px-6">
              {auditLogs.map((entry) => (
                <li key={entry.id} className="flex gap-3 py-4">
                  <span className={`mt-0.5 grid h-8 w-8 shrink-0 place-items-center rounded-full ${entry.outcome === 'failed' ? 'bg-rose-50 text-rose-700' : entry.outcome === 'planned' ? 'bg-amber-50 text-amber-700' : 'bg-emerald-50 text-emerald-700'}`}>
                    {entry.outcome === 'failed' ? '!' : entry.outcome === 'planned' ? '·' : '✓'}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
                      <p className="text-sm font-medium capitalize text-slate-800">{actionLabel(entry.action)}</p>
                      <time className="text-xs text-slate-500" dateTime={entry.occurred_at}>
                        {new Date(entry.occurred_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}
                      </time>
                    </div>
                    <p className="mt-1 truncate text-xs text-slate-500">
                      {entry.details?.resource_id || entry.managed_resource_id || entry.actor} · {entry.outcome}
                    </p>
                  </div>
                </li>
              ))}
              {auditLogs.length === 0 && (
                <li className="py-12 text-center text-sm text-slate-500">No activity recorded yet.</li>
              )}
            </ol>
            <div className="border-t border-slate-100 px-5 py-3 text-xs text-slate-500 sm:px-6">
              Feed refreshes every 30 seconds. Dry runs are recorded as planned actions.
            </div>
          </section>
        </div>
      </main>
    </div>
  );
}
