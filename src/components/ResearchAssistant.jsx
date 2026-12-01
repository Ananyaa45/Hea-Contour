import { useState, useEffect, useMemo } from 'react';
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ScatterChart,
  Scatter,
  ZAxis,
  Cell,
} from 'recharts';
import { calculateAlloyProperties } from '../services/alloyCalculator';

const DEFAULT_ELEMENTS = [
  'Al', 'Co', 'Cr', 'Fe', 'Ni', 'Mn', 'Cu', 'Ti',
  'Mo', 'Nb', 'Ta', 'W', 'V', 'Zr', 'Hf', 'Mg', 'Li', 'Sc', 'Si',
];

const HISTORY_STORAGE_KEY = 'hea_research_history_v1';

const QUICK_GOALS = [
  {
    label: 'Lightweight Aerospace',
    goal: 'Find lightweight solid-solution HEAs with density below 6.5 g/cm3 and high yield strength using Al and Ti',
  },
  {
    label: 'Ultra-High Strength',
    goal: 'Discover high strength FCC+BCC alloys with high hardness and reliable in-distribution ML confidence',
  },
  {
    label: 'Refractory High-Temp',
    goal: 'Design refractory Mo Nb Ta W V Ti alloys with high melting temperature and high yield strength',
  },
  {
    label: 'Ductile FCC Variant',
    goal: 'Explore near-equiatomic FCC Co Cr Fe Ni variants without Cu for balanced strength and ductility',
  },
];

function ReliabilityBadge({ reliability }) {
  if (!reliability) return null;
  const tier = reliability.reliability_tier;
  const isOod = reliability.out_of_distribution;

  let bg = 'rgba(117, 253, 0, 0.14)';
  let border = 'rgba(117, 253, 0, 0.45)';
  let color = 'var(--secondary-container)';
  let label = `HIGH · ${(reliability.confidence * 100).toFixed(0)}%`;

  if (isOod || tier === 'low_ood') {
    bg = 'rgba(147, 0, 10, 0.25)';
    border = 'rgba(255, 180, 171, 0.5)';
    color = 'var(--error)';
    label = `OOD · ${(reliability.confidence * 100).toFixed(0)}%`;
  } else if (tier === 'moderate') {
    bg = 'rgba(255, 183, 77, 0.15)';
    border = 'rgba(255, 183, 77, 0.45)';
    color = '#ffb74d';
    label = `MOD · ${(reliability.confidence * 100).toFixed(0)}%`;
  }

  return (
    <span
      className="font-mono"
      title={(reliability.warnings || []).join(' ') || 'In-distribution KNN prediction'}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: '4px',
        fontSize: '10px',
        fontWeight: 'bold',
        padding: '2px 7px',
        borderRadius: '4px',
        background: bg,
        border: `1px solid ${border}`,
        color,
        whiteSpace: 'nowrap',
      }}
    >
      {isOod ? '!' : '✓'} {label}
    </span>
  );
}

export function ResearchAssistant({ setComp, setData, onInspectDashboard }) {
  const [availableElements, setAvailableElements] = useState(DEFAULT_ELEMENTS);
  const [goalInput, setGoalInput] = useState(QUICK_GOALS[0].goal);
  const [showConstraints, setShowConstraints] = useState(false);

  // Constraint controls
  const [requiredElements, setRequiredElements] = useState([]);
  const [excludedElements, setExcludedElements] = useState([]);
  const [minElements, setMinElements] = useState(4);
  const [maxElements, setMaxElements] = useState(5);
  const [minPct, setMinPct] = useState(5);
  const [maxPct, setMaxPct] = useState(45);
  const [maxDensity, setMaxDensity] = useState('');
  const [targetPhase, setTargetPhase] = useState('ANY');
  const [nCandidates, setNCandidates] = useState(30);
  const [includeOod, setIncludeOod] = useState(true);
  const [useConstraintsOverride, setUseConstraintsOverride] = useState(false);

  // Research & chat state
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [messages, setMessages] = useState([
    {
      role: 'assistant',
      content:
        'Describe a target alloy property profile (e.g., density, strength, hardness, phase, or elements). I will plan constraints, run bounded ML-coupled searches, refine top candidates, and cross-check experimental database matches.',
    },
  ]);
  const [activeResult, setActiveResult] = useState(null);
  const [compareIds, setCompareIds] = useState([]);
  const [chartMode, setChartMode] = useState('properties'); // 'properties' | 'tradeoff'
  const [showTrace, setShowTrace] = useState(true);
  const [loadedFormulaNotice, setLoadedFormulaNotice] = useState(null);
  const [llmStatus, setLlmStatus] = useState(null);

  // Research history persisted in localStorage
  const [history, setHistory] = useState(() => {
    try {
      const raw = localStorage.getItem(HISTORY_STORAGE_KEY);
      return raw ? JSON.parse(raw) : [];
    } catch {
      return [];
    }
  });

  useEffect(() => {
    fetch('/api/agent/status')
      .then((res) => (res.ok ? res.json() : null))
      .then((payload) => setLlmStatus(payload))
      .catch(() => setLlmStatus(null));
  }, []);

  useEffect(() => {
    fetch('/api/elements')
      .then((res) => (res.ok ? res.json() : null))
      .then((payload) => {
        if (payload?.elements?.length) {
          setAvailableElements(payload.elements);
        }
      })
      .catch(() => {
        // Keep DEFAULT_ELEMENTS fallback when offline
      });
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem(HISTORY_STORAGE_KEY, JSON.stringify(history.slice(0, 15)));
    } catch {
      // Ignore storage quota errors
    }
  }, [history]);

  const toggleElementRole = (el, role) => {
    setUseConstraintsOverride(true);
    if (role === 'required') {
      setExcludedElements((prev) => prev.filter((x) => x !== el));
      setRequiredElements((prev) =>
        prev.includes(el) ? prev.filter((x) => x !== el) : [...prev, el]
      );
    } else {
      setRequiredElements((prev) => prev.filter((x) => x !== el));
      setExcludedElements((prev) =>
        prev.includes(el) ? prev.filter((x) => x !== el) : [...prev, el]
      );
    }
  };

  const handleRunResearch = async (customGoal) => {
    const activeGoal = (customGoal ?? goalInput).trim();
    if (activeGoal.length < 3) {
      setError('Please enter a research goal of at least 3 characters.');
      return;
    }

    setLoading(true);
    setError(null);

    const nextMessages = [...messages, { role: 'user', content: activeGoal }];
    setMessages(nextMessages);

    const payload = {
      goal: activeGoal,
      n_candidates: Number(nCandidates) || 30,
      top_k: 8,
      include_ood: includeOod,
      use_llm: true,
      history: nextMessages.slice(-6).map((m) => ({ role: m.role, content: m.content })),
    };

    if (useConstraintsOverride) {
      payload.constraints = {
        required_elements: requiredElements,
        excluded_elements: excludedElements,
        min_elements: Number(minElements),
        max_elements: Number(maxElements),
        min_pct: Number(minPct),
        max_pct: Number(maxPct),
        max_density: maxDensity ? Number(maxDensity) : null,
        target_phase: targetPhase === 'ANY' ? null : targetPhase,
      };
    }

    try {
      const response = await fetch('/api/agent/research', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });

      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        const detail = Array.isArray(body?.detail)
          ? body.detail.map((d) => d.msg || JSON.stringify(d)).join('; ')
          : body?.detail || `Server returned ${response.status}`;
        throw new Error(detail);
      }

      setActiveResult(body);
      const defaultCompare = (body.top_candidates || []).slice(0, 2).map((c) => c.id);
      setCompareIds(defaultCompare);

      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: body.interpretation,
          mode: body.mode,
          focusTags: body.plan?.focus_tags || [],
          trace: body.tool_trace || [],
        },
      ]);

      const historyEntry = {
        id: `${Date.now()}`,
        timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
        goal: activeGoal,
        topFormula: body.top_candidates?.[0]?.formula || 'None',
        topScore: body.top_candidates?.[0]?.score ?? 0,
        result: body,
      };
      setHistory((prev) => [historyEntry, ...prev].slice(0, 15));
    } catch (err) {
      setError(`Research agent failed: ${err.message}`);
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: `Request could not be completed: ${err.message}`,
          isError: true,
        },
      ]);
    } finally {
      setLoading(false);
    }
  };

  const handleLoadToDashboard = (cand, switchTab = false) => {
    const cleanComp = { ...cand.composition };
    setComp(cleanComp);
    const calc = calculateAlloyProperties(cleanComp);
    if (calc) {
      setData(calc);
    }
    setLoadedFormulaNotice(`Loaded ${cand.formula} into active workspace.`);
    setTimeout(() => setLoadedFormulaNotice(null), 3500);
    if (switchTab && onInspectDashboard) {
      onInspectDashboard();
    }
  };

  const toggleCompareCandidate = (id) => {
    setCompareIds((prev) => {
      if (prev.includes(id)) return prev.filter((x) => x !== id);
      if (prev.length >= 4) return [...prev.slice(1), id];
      return [...prev, id];
    });
  };

  const comparedCandidates = useMemo(() => {
    if (!activeResult?.top_candidates) return [];
    return activeResult.top_candidates.filter((c) => compareIds.includes(c.id));
  }, [activeResult, compareIds]);

  const chartData = useMemo(() => {
    if (!activeResult?.top_candidates) return [];
    return activeResult.top_candidates.map((c) => ({
      name: c.formula.length > 14 ? `${c.formula.slice(0, 13)}…` : c.formula,
      fullFormula: c.formula,
      YS_pred: c.ml?.YS_pred ?? 0,
      YS_uncertainty: c.ml?.YS_uncertainty ?? 0,
      HV_pred: c.ml?.HV_pred ?? 0,
      HV_uncertainty: c.ml?.HV_uncertainty ?? 0,
      rho: c.physics?.rho ?? 0,
      score: c.score ?? 0,
      confidence: c.reliability?.confidence ?? 0,
      ood: Boolean(c.reliability?.out_of_distribution),
    }));
  }, [activeResult]);

  return (
    <div className="dashboard-grid" style={{ alignItems: 'start' }}>
      {/* LLM provider status (never exposes the API key) */}
      <aside style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <div className="glass-panel" style={{ padding: '12px', display: 'flex', flexDirection: 'column', gap: '5px' }}>
          <div style={{ fontSize: '12px', fontWeight: 700 }}>AI Provider · OpenAI</div>
          <div style={{ fontSize: '11px', color: 'var(--on-surface-variant)' }}>
            {llmStatus?.configured
              ? `API key configured · ${llmStatus.model || 'gpt-4o-mini'}`
              : llmStatus
                ? 'API key not configured · using built-in scientific planner'
                : 'Checking server AI configuration…'}
          </div>
          {!llmStatus?.configured && llmStatus && (
            <div style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>
              Add OPENAI_API_KEY in Vercel → Project → Settings → Environment Variables, then redeploy.
            </div>
          )}
        </div>
      </aside>
      {/* Left Sidebar: History & Constraints */}
      <aside style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        {/* Research History */}
        <div className="glass-panel" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <h3 style={{ margin: 0, fontSize: '14px', display: 'flex', alignItems: 'center', gap: '6px' }}>
              <span className="material-symbols-outlined" style={{ fontSize: '18px' }}>history</span>
              Research History
            </h3>
            {history.length > 0 && (
              <button
                className="btn-secondary"
                style={{ padding: '2px 8px', fontSize: '10px', minHeight: 'auto', margin: 0 }}
                onClick={() => setHistory([])}
              >
                Clear
              </button>
            )}
          </div>

          {history.length === 0 ? (
            <p style={{ margin: 0, fontSize: '12px', color: 'var(--on-surface-variant)' }}>
              Run a research goal to save and revisit discovery sessions.
            </p>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', maxHeight: '240px', overflowY: 'auto' }}>
              {history.map((item) => (
                <button
                  key={item.id}
                  className="btn-secondary"
                  style={{
                    flexDirection: 'column',
                    alignItems: 'flex-start',
                    padding: '8px 10px',
                    gap: '3px',
                    textAlign: 'left',
                    background:
                      activeResult?.goal === item.goal &&
                      activeResult?.top_candidates?.[0]?.formula === item.topFormula
                        ? 'rgba(0, 229, 255, 0.08)'
                        : 'var(--surface-container-low)',
                  }}
                  onClick={() => {
                    setGoalInput(item.goal);
                    setActiveResult(item.result);
                    setCompareIds((item.result.top_candidates || []).slice(0, 2).map((c) => c.id));
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', width: '100%', fontSize: '10px', color: 'var(--on-surface-variant)' }}>
                    <span className="font-mono">{item.timestamp}</span>
                    <span className="font-mono" style={{ color: 'var(--secondary-container)' }}>
                      {Number(item.topScore).toFixed(1)} pts
                    </span>
                  </div>
                  <div style={{ fontSize: '12px', fontWeight: 600, color: 'var(--primary-container)', width: '100%', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {item.topFormula}
                  </div>
                  <div style={{ fontSize: '11px', color: 'var(--on-surface-variant)', width: '100%', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {item.goal}
                  </div>
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Constraint Controls */}
        <div className="glass-panel" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <h3 style={{ margin: 0, fontSize: '14px', display: 'flex', alignItems: 'center', gap: '6px' }}>
              <span className="material-symbols-outlined" style={{ fontSize: '18px' }}>tune</span>
              Search Constraints
            </h3>
            <button
              className="btn-secondary"
              style={{ padding: '2px 8px', fontSize: '10px', minHeight: 'auto', margin: 0 }}
              onClick={() => setShowConstraints((v) => !v)}
            >
              {showConstraints ? 'Hide' : 'Configure'}
            </button>
          </div>

          <label style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '11px', color: 'var(--on-surface-variant)', cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={useConstraintsOverride}
              onChange={(e) => setUseConstraintsOverride(e.target.checked)}
            />
            Lock manual constraints (otherwise inferred from prompt)
          </label>

          {showConstraints && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', fontSize: '12px' }}>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
                <label>
                  <span style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>Min Elements</span>
                  <input
                    type="number"
                    min={2}
                    max={8}
                    value={minElements}
                    onChange={(e) => {
                      setUseConstraintsOverride(true);
                      setMinElements(Number(e.target.value));
                    }}
                    style={{ width: '100%', padding: '6px', background: 'var(--surface-container-lowest)', color: 'var(--on-surface)', border: '1px solid var(--outline-variant)', borderRadius: '4px' }}
                  />
                </label>
                <label>
                  <span style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>Max Elements</span>
                  <input
                    type="number"
                    min={2}
                    max={8}
                    value={maxElements}
                    onChange={(e) => {
                      setUseConstraintsOverride(true);
                      setMaxElements(Number(e.target.value));
                    }}
                    style={{ width: '100%', padding: '6px', background: 'var(--surface-container-lowest)', color: 'var(--on-surface)', border: '1px solid var(--outline-variant)', borderRadius: '4px' }}
                  />
                </label>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
                <label>
                  <span style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>Min At.%</span>
                  <input
                    type="number"
                    min={1}
                    max={40}
                    value={minPct}
                    onChange={(e) => {
                      setUseConstraintsOverride(true);
                      setMinPct(Number(e.target.value));
                    }}
                    style={{ width: '100%', padding: '6px', background: 'var(--surface-container-lowest)', color: 'var(--on-surface)', border: '1px solid var(--outline-variant)', borderRadius: '4px' }}
                  />
                </label>
                <label>
                  <span style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>Max At.%</span>
                  <input
                    type="number"
                    min={10}
                    max={90}
                    value={maxPct}
                    onChange={(e) => {
                      setUseConstraintsOverride(true);
                      setMaxPct(Number(e.target.value));
                    }}
                    style={{ width: '100%', padding: '6px', background: 'var(--surface-container-lowest)', color: 'var(--on-surface)', border: '1px solid var(--outline-variant)', borderRadius: '4px' }}
                  />
                </label>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
                <label>
                  <span style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>Target Phase</span>
                  <select
                    value={targetPhase}
                    onChange={(e) => {
                      setUseConstraintsOverride(true);
                      setTargetPhase(e.target.value);
                    }}
                  >
                    <option value="ANY">Any Phase</option>
                    <option value="FCC">FCC</option>
                    <option value="BCC">BCC</option>
                    <option value="FCC+BCC">FCC+BCC</option>
                  </select>
                </label>
                <label>
                  <span style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>Max ρ (g/cm³)</span>
                  <input
                    type="number"
                    step="0.5"
                    placeholder="e.g. 6.5"
                    value={maxDensity}
                    onChange={(e) => {
                      setUseConstraintsOverride(true);
                      setMaxDensity(e.target.value);
                    }}
                    style={{ width: '100%', padding: '8px 6px', background: 'var(--surface-container-lowest)', color: 'var(--on-surface)', border: '1px solid var(--outline-variant)', borderRadius: '4px' }}
                  />
                </label>
              </div>

              <label>
                <span style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>
                  Candidate Budget ({nCandidates} bounded)
                </span>
                <input
                  type="range"
                  min={10}
                  max={100}
                  step={5}
                  value={nCandidates}
                  onChange={(e) => setNCandidates(Number(e.target.value))}
                />
              </label>

              <label style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '11px', color: 'var(--on-surface-variant)' }}>
                <input
                  type="checkbox"
                  checked={includeOod}
                  onChange={(e) => setIncludeOod(e.target.checked)}
                />
                Include OOD candidates (flagged)
              </label>

              <div>
                <div style={{ fontSize: '10px', color: 'var(--on-surface-variant)', marginBottom: '4px' }}>
                  Require Elements (click to toggle)
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
                  {availableElements.slice(0, 15).map((el) => {
                    const isReq = requiredElements.includes(el);
                    const isExc = excludedElements.includes(el);
                    return (
                      <button
                        key={el}
                        type="button"
                        onClick={() => toggleElementRole(el, 'required')}
                        onContextMenu={(e) => {
                          e.preventDefault();
                          toggleElementRole(el, 'excluded');
                        }}
                        title="Left-click: Require | Right-click: Exclude"
                        style={{
                          padding: '3px 7px',
                          fontSize: '11px',
                          minHeight: 'auto',
                          margin: 0,
                          background: isReq
                            ? 'var(--primary-container)'
                            : isExc
                            ? 'var(--error-container)'
                            : 'var(--surface-container-low)',
                          color: isReq
                            ? 'var(--on-primary)'
                            : isExc
                            ? 'var(--on-error-container)'
                            : 'var(--on-surface)',
                          border: '1px solid var(--outline-variant)',
                        }}
                      >
                        {isExc ? `×${el}` : el}
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>
          )}
        </div>
      </aside>

      {/* Main Research Workspace */}
      <section style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        {/* Chat & Research Goal Input */}
        <div className="glass-panel" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
            <div>
              <h2 style={{ fontSize: '20px', margin: 0, color: 'var(--primary-container)', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <span className="material-symbols-outlined">psychology</span>
                AI Alloy Research Assistant
              </h2>
              <p style={{ margin: '2px 0 0', fontSize: '12px', color: 'var(--on-surface-variant)' }}>
                Natural-language planning · Bounded ML &amp; physics evaluation · Uncertainty &amp; OOD auditing
              </p>
            </div>
            {activeResult && (
              <span className="font-mono" style={{ fontSize: '10px', padding: '4px 8px', borderRadius: '4px', background: 'var(--surface-container-high)', border: '1px solid var(--outline-variant)', color: 'var(--secondary-container)' }}>
                MODE: {activeResult.mode === 'llm_agent' ? 'LLM TOOL AGENT' : 'SCIENTIFIC PLANNER'}
              </span>
            )}
          </div>

          {/* Quick Prompt Presets */}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
            {QUICK_GOALS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className="btn-secondary"
                style={{ padding: '4px 10px', fontSize: '11px', minHeight: 'auto', margin: 0 }}
                onClick={() => {
                  setGoalInput(preset.goal);
                  handleRunResearch(preset.goal);
                }}
                disabled={loading}
              >
                {preset.label}
              </button>
            ))}
          </div>

          {/* Conversation Stream */}
          <div style={{
            display: 'flex',
            flexDirection: 'column',
            gap: '10px',
            maxHeight: '300px',
            overflowY: 'auto',
            padding: '12px',
            background: 'var(--surface-container-lowest)',
            borderRadius: '6px',
            border: '1px solid var(--outline-variant)',
          }}>
            {messages.map((msg, idx) => (
              <div
                key={idx}
                style={{
                  alignSelf: msg.role === 'user' ? 'flex-end' : 'flex-start',
                  maxWidth: '90%',
                  padding: '10px 12px',
                  borderRadius: '8px',
                  background:
                    msg.role === 'user'
                      ? 'rgba(0, 229, 255, 0.12)'
                      : msg.isError
                      ? 'rgba(147, 0, 10, 0.25)'
                      : 'var(--surface-container)',
                  border: `1px solid ${
                    msg.role === 'user'
                      ? 'rgba(0, 229, 255, 0.35)'
                      : msg.isError
                      ? 'var(--error)'
                      : 'var(--outline-variant)'
                  }`,
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '12px', marginBottom: '4px' }}>
                  <span className="font-mono" style={{ fontSize: '10px', color: msg.role === 'user' ? 'var(--primary-container)' : 'var(--secondary-container)', textTransform: 'uppercase' }}>
                    {msg.role === 'user' ? 'Researcher' : 'HEA Agent'}
                  </span>
                  {msg.focusTags?.length > 0 && (
                    <span className="font-mono" style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>
                      [{msg.focusTags.join(', ')}]
                    </span>
                  )}
                </div>
                <div style={{ fontSize: '13px', lineHeight: 1.5 }}>{msg.content}</div>

                {msg.trace?.length > 0 && showTrace && (
                  <div style={{ marginTop: '8px', paddingTop: '8px', borderTop: '1px solid rgba(255,255,255,0.06)', display: 'flex', flexDirection: 'column', gap: '4px' }}>
                    {msg.trace.map((step) => (
                      <div key={step.step} className="font-mono" style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>
                        <span style={{ color: 'var(--primary-container)' }}>[{step.step}. {step.tool}]</span> {step.summary}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>

          {/* Goal Input Form */}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              handleRunResearch();
            }}
            style={{ display: 'flex', gap: '10px', alignItems: 'center', flexWrap: 'wrap' }}
          >
            <input
              type="text"
              value={goalInput}
              onChange={(e) => setGoalInput(e.target.value)}
              placeholder="e.g., Find lightweight Al-Ti-Nb alloys with density < 6.5 g/cm3 and high yield strength..."
              style={{ flex: 1, minWidth: '240px', padding: '10px 14px', fontSize: '13px' }}
            />
            <button
              type="button"
              className="btn-secondary"
              style={{ padding: '10px 12px', margin: 0 }}
              onClick={() => setShowTrace((v) => !v)}
              title="Toggle agent tool-call trace"
            >
              {showTrace ? 'Hide Trace' : 'Show Trace'}
            </button>
            <button
              type="submit"
              className="btn-primary"
              disabled={loading}
              style={{ padding: '10px 18px', margin: 0 }}
            >
              <span className="material-symbols-outlined" style={{ fontSize: '18px' }}>rocket_launch</span>
              {loading ? 'Researching...' : 'Run Discovery'}
            </button>
          </form>

          {error && (
            <div style={{ padding: '8px 12px', borderRadius: '4px', background: 'rgba(147,0,10,0.2)', border: '1px solid var(--error)', color: 'var(--error)', fontSize: '12px' }}>
              {error}
            </div>
          )}

          {loadedFormulaNotice && (
            <div style={{ padding: '8px 12px', borderRadius: '4px', background: 'rgba(117,253,0,0.12)', border: '1px solid var(--secondary-container)', color: 'var(--secondary-container)', fontSize: '12px' }}>
              {loadedFormulaNotice}
            </div>
          )}
        </div>

        {/* Results Dashboard */}
        {activeResult && (
          <>
            {/* Summary Metrics & Scientific Distinction Notice */}
            <div className="bento-grid">
              <div className="glass-panel" style={{ borderLeft: '4px solid var(--primary-container)' }}>
                <div className="font-mono" style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>EVALUATED CANDIDATES</div>
                <div className="font-display" style={{ fontSize: '28px', fontWeight: 'bold', color: 'var(--primary-container)' }}>
                  {activeResult.candidates_evaluated}
                </div>
                <div style={{ fontSize: '11px', color: 'var(--on-surface-variant)' }}>
                  {activeResult.candidates_failed} failed · {activeResult.ood_count} flagged OOD
                </div>
              </div>

              <div className="glass-panel" style={{ borderLeft: '4px solid var(--secondary-container)' }}>
                <div className="font-mono" style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>TOP ML YIELD STRENGTH</div>
                <div className="font-display" style={{ fontSize: '28px', fontWeight: 'bold', color: 'var(--secondary-container)' }}>
                  {activeResult.comparison_summary?.highest_ys?.YS_pred ?? '—'} <span style={{ fontSize: '13px' }}>MPa</span>
                </div>
                <div className="font-mono" style={{ fontSize: '11px', color: 'var(--on-surface-variant)' }}>
                  {activeResult.comparison_summary?.highest_ys?.formula} (±{activeResult.comparison_summary?.highest_ys?.YS_uncertainty ?? 0} MPa)
                </div>
              </div>

              <div className="glass-panel" style={{ borderLeft: '4px solid var(--tertiary-container)' }}>
                <div className="font-mono" style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>LOWEST DENSITY</div>
                <div className="font-display" style={{ fontSize: '28px', fontWeight: 'bold', color: 'var(--tertiary)' }}>
                  {activeResult.comparison_summary?.lowest_density?.rho ?? '—'} <span style={{ fontSize: '13px' }}>g/cm³</span>
                </div>
                <div className="font-mono" style={{ fontSize: '11px', color: 'var(--on-surface-variant)' }}>
                  {activeResult.comparison_summary?.lowest_density?.formula}
                </div>
              </div>
            </div>

            {/* Predicted Properties Visualization */}
            <div className="glass-panel" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
                <div>
                  <h3 style={{ margin: 0, fontSize: '15px' }}>Predicted Properties Visualization (ML Estimates)</h3>
                  <span style={{ fontSize: '11px', color: 'var(--on-surface-variant)' }}>
                    Cyan = In-distribution KNN prediction · Coral = Out-of-distribution (higher extrapolation risk)
                  </span>
                </div>
                <div style={{ display: 'flex', gap: '6px' }}>
                  <button
                    className={chartMode === 'properties' ? 'btn-primary' : 'btn-secondary'}
                    style={{ padding: '4px 10px', fontSize: '11px', minHeight: 'auto', margin: 0 }}
                    onClick={() => setChartMode('properties')}
                  >
                    YS &amp; HV Bars
                  </button>
                  <button
                    className={chartMode === 'tradeoff' ? 'btn-primary' : 'btn-secondary'}
                    style={{ padding: '4px 10px', fontSize: '11px', minHeight: 'auto', margin: 0 }}
                    onClick={() => setChartMode('tradeoff')}
                  >
                    Strength vs Density
                  </button>
                </div>
              </div>

              <div style={{ width: '100%', height: '270px' }}>
                <ResponsiveContainer width="100%" height="100%">
                  {chartMode === 'properties' ? (
                    <BarChart data={chartData} margin={{ top: 10, right: 20, left: 0, bottom: 20 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.08)" />
                      <XAxis dataKey="name" tick={{ fill: '#bac9cc', fontSize: 10 }} angle={-15} textAnchor="end" />
                      <YAxis yAxisId="left" tick={{ fill: '#00e5ff', fontSize: 11 }} label={{ value: 'YS (MPa)', angle: -90, position: 'insideLeft', fill: '#00e5ff', fontSize: 10 }} />
                      <YAxis yAxisId="right" orientation="right" tick={{ fill: '#75fd00', fontSize: 11 }} label={{ value: 'HV', angle: 90, position: 'insideRight', fill: '#75fd00', fontSize: 10 }} />
                      <Tooltip
                        contentStyle={{ background: '#1a1c1f', border: '1px solid #3b494c', borderRadius: '6px', fontSize: '12px' }}
                        formatter={(val, name) => [val, name]}
                        labelFormatter={(_, payload) => payload?.[0]?.payload?.fullFormula || ''}
                      />
                      <Bar yAxisId="left" dataKey="YS_pred" name="ML YS (MPa)" radius={[4, 4, 0, 0]}>
                        {chartData.map((entry, idx) => (
                          <Cell key={idx} fill={entry.ood ? '#ffb4ab' : '#00e5ff'} />
                        ))}
                      </Bar>
                      <Bar yAxisId="right" dataKey="HV_pred" name="ML HV" fill="#75fd00" radius={[4, 4, 0, 0]} />
                    </BarChart>
                  ) : (
                    <ScatterChart margin={{ top: 10, right: 20, left: 0, bottom: 10 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.08)" />
                      <XAxis type="number" dataKey="rho" name="Density" unit=" g/cm³" tick={{ fill: '#bac9cc', fontSize: 11 }} />
                      <YAxis type="number" dataKey="YS_pred" name="ML Yield Strength" unit=" MPa" tick={{ fill: '#bac9cc', fontSize: 11 }} />
                      <ZAxis type="number" dataKey="score" range={[80, 320]} name="Score" />
                      <Tooltip
                        cursor={{ strokeDasharray: '3 3' }}
                        contentStyle={{ background: '#1a1c1f', border: '1px solid #3b494c', borderRadius: '6px', fontSize: '12px' }}
                        formatter={(val, name) => [val, name]}
                        labelFormatter={(_, payload) => payload?.[0]?.payload?.fullFormula || ''}
                      />
                      <Scatter name="Candidates" data={chartData}>
                        {chartData.map((entry, idx) => (
                          <Cell key={idx} fill={entry.ood ? '#ffb4ab' : '#00e5ff'} />
                        ))}
                      </Scatter>
                    </ScatterChart>
                  )}
                </ResponsiveContainer>
              </div>
            </div>

            {/* Candidate Ranking Table */}
            <div className="glass-panel" style={{ overflowX: 'auto' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '12px', flexWrap: 'wrap', gap: '8px' }}>
                <h3 style={{ margin: 0, fontSize: '15px' }}>Ranked Alloy Candidates (Check up to 4 to Compare)</h3>
                <span className="font-mono" style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>
                  ML Predictions vs Closest Experimental Database Alloys
                </span>
              </div>

              <table>
                <thead>
                  <tr>
                    <th>Compare</th>
                    <th>#</th>
                    <th>Formula</th>
                    <th>Phase</th>
                    <th>ML YS ± Unc</th>
                    <th>ML HV ± Unc</th>
                    <th>ρ (g/cm³)</th>
                    <th>Reliability</th>
                    <th>Closest Expt. Match</th>
                    <th>Score</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {(activeResult.top_candidates || []).map((cand) => {
                    const checked = compareIds.includes(cand.id);
                    const cm = cand.closest_experimental_match;
                    return (
                      <tr key={cand.id}>
                        <td>
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleCompareCandidate(cand.id)}
                          />
                        </td>
                        <td>{cand.rank}</td>
                        <td style={{ color: 'var(--primary-container)', fontWeight: 'bold' }}>{cand.formula}</td>
                        <td>{cand.physics?.predicted_phase}</td>
                        <td>
                          {cand.ml?.YS_pred} <span style={{ color: 'var(--on-surface-variant)', fontSize: '11px' }}>±{cand.ml?.YS_uncertainty}</span>
                        </td>
                        <td>
                          {cand.ml?.HV_pred} <span style={{ color: 'var(--on-surface-variant)', fontSize: '11px' }}>±{cand.ml?.HV_uncertainty}</span>
                        </td>
                        <td>{cand.physics?.rho}</td>
                        <td>
                          <ReliabilityBadge reliability={cand.reliability} />
                        </td>
                        <td style={{ fontSize: '11px' }}>
                          {cm ? (
                            <div>
                              <span style={{ color: 'var(--tertiary)' }}>{cm.name}</span>
                              <div style={{ fontSize: '10px', color: 'var(--on-surface-variant)' }}>
                                Expt YS: {cm.ys ?? '—'} · HV: {cm.hv ?? '—'} · d={cm.distance}
                              </div>
                            </div>
                          ) : (
                            '—'
                          )}
                        </td>
                        <td style={{ color: 'var(--secondary-container)', fontWeight: 'bold' }}>{cand.score}</td>
                        <td>
                          <button
                            className="btn-secondary"
                            style={{ padding: '4px 8px', fontSize: '10px', minHeight: 'auto', margin: 0 }}
                            onClick={() => handleLoadToDashboard(cand, true)}
                          >
                            Inspect
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {/* Side-by-Side Candidate Comparison */}
            {comparedCandidates.length >= 2 && (
              <div className="glass-panel" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
                <h3 style={{ margin: 0, fontSize: '15px', display: 'flex', alignItems: 'center', gap: '6px' }}>
                  <span className="material-symbols-outlined" style={{ fontSize: '18px' }}>compare_arrows</span>
                  Side-by-Side Candidate Comparison ({comparedCandidates.length} Selected)
                </h3>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '12px' }}>
                  {comparedCandidates.map((c) => (
                    <div
                      key={c.id}
                      style={{
                        background: 'var(--surface-container-low)',
                        border: '1px solid var(--outline-variant)',
                        borderRadius: '6px',
                        padding: '12px',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: '8px',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <span className="font-mono" style={{ fontWeight: 'bold', color: 'var(--primary-container)', fontSize: '13px' }}>
                          #{c.rank} {c.formula}
                        </span>
                        <ReliabilityBadge reliability={c.reliability} />
                      </div>

                      <div className="font-mono" style={{ fontSize: '11px', display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '4px' }}>
                        <span>ML YS: <b>{c.ml?.YS_pred}±{c.ml?.YS_uncertainty}</b></span>
                        <span>ML HV: <b>{c.ml?.HV_pred}±{c.ml?.HV_uncertainty}</b></span>
                        <span>VEC: <b>{c.physics?.VEC}</b></span>
                        <span>δ: <b>{c.physics?.delta}%</b></span>
                        <span>Ω: <b>{c.physics?.omega}</b></span>
                        <span>ρ: <b>{c.physics?.rho}</b></span>
                        <span>Tm: <b>{c.physics?.Tm} K</b></span>
                        <span>Phase: <b>{c.physics?.predicted_phase}</b></span>
                      </div>

                      {c.reliability?.warnings?.length > 0 && (
                        <div style={{ fontSize: '10px', color: 'var(--error)', background: 'rgba(147,0,10,0.18)', padding: '6px', borderRadius: '4px' }}>
                          {c.reliability.warnings[0]}
                        </div>
                      )}

                      <button
                        className="btn-secondary"
                        style={{ padding: '6px 10px', fontSize: '11px', marginTop: 'auto' }}
                        onClick={() => handleLoadToDashboard(c, false)}
                      >
                        Load Composition
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Scientific Caveats */}
            {activeResult.scientific_caveats?.length > 0 && (
              <div className="glass-panel" style={{ background: 'var(--surface-container-low)', fontSize: '11px', color: 'var(--on-surface-variant)' }}>
                <strong style={{ color: 'var(--on-surface)' }}>Scientific Reliability &amp; Data Provenance Notes:</strong>
                <ul style={{ margin: '6px 0 0 18px', padding: 0 }}>
                  {activeResult.scientific_caveats.map((note, idx) => (
                    <li key={idx}>{note}</li>
                  ))}
                </ul>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}
