// ProviderSettings: the "Models" section of the settings.
//
// Providers are shown as a card gallery with at-a-glance status; adding one
// opens a guided dialog (AddProviderDialog). Routing is presented task-first:
// a single default model, then plain-language per-capability overrides.
//
// Data: GET/POST/PUT/DELETE /config/providers, GET/PUT /config/routing,
// GET /config/models/all. UI-only redesign; the gateway contract is unchanged.

import type React from 'react';
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { Icon } from '../../../components/icons/Icon';
import { ProviderLogo } from '../../../components/icons/ProviderLogo';
import { isNetworkError } from '../../../lib/data/client';
import { useStore } from '../../../lib/store/store';
import {
  addProvider,
  getProviders,
  getRouting,
  listAllModels,
  type ProviderEntry,
  type ProviderSpec,
  type RoutingResponse,
  removeProvider,
  setRouting,
  testConnection,
  updateProvider,
} from '../data';
import {
  AddProviderDialog,
  PRIMARY_PROVIDER,
  PROVIDER_KINDS,
  type ProviderFormInitial,
} from './AddProviderDialog';
import styles from './ProviderSettings.module.css';
import { PageHeader } from '../../../components/ui/PageHeader';
import { Banner } from './panel';
import { applyRoutingChanges, type CapabilityModels, modelsByCapability } from './routingChanges';
import panelStyles from './panel.module.css';

const NO_KEY_KINDS = new Set(['ollama']);

const ENGINE_UNREACHABLE = "Hachi can't reach its engine. Check that it is running, then retry.";

/**
 * Capability slots that have no router implementation yet.
 * These are rendered as disabled rows with a "not configurable yet" hint
 * rather than as functional model selects.
 */
const STUB_CAPABILITIES = new Set([
  'embeddings',
  'speech_to_text',
  'text_to_speech',
  'web_search',
  'realtime',
]);

// Best-effort icon + hint for a routing capability, matched on its name. Falls
// back to a neutral chip icon for capabilities we don't recognize.
function capMeta(name: string): { icon: string; desc?: string } {
  const n = name.toLowerCase();
  if (/(reason|think|deep|plan|complex)/.test(n))
    return { icon: 'brain', desc: 'hard, multi-step problems' };
  if (/(cod|program|dev|engineer)/.test(n))
    return { icon: 'terminal', desc: 'writing & editing code' };
  if (/(vision|image|ocr|screenshot|see)/.test(n))
    return { icon: 'image', desc: 'images & screenshots' };
  if (/(fast|quick|chat|cheap|small|light|simple)/.test(n))
    return { icon: 'zap', desc: 'short, fast turns' };
  if (/(embed|search|retriev|rank)/.test(n))
    return { icon: 'search', desc: 'embeddings & retrieval' };
  if (/(summar|extract|write|draft|format)/.test(n)) return { icon: 'file-text' };
  return { icon: 'cpu' };
}

function ModelSelect({
  value,
  onChange,
  allModels,
  placeholder,
  className,
  id,
  label,
}: {
  id?: string;
  label?: string;
  value: string;
  onChange: (v: string) => void;
  allModels: Record<string, string[]>;
  placeholder: string;
  className?: string;
}) {
  const grouped = Object.entries(allModels).filter(([, m]) => m && m.length > 0);
  const known = new Set(grouped.flatMap(([, m]) => m));
  return (
    <select
      id={id}
      aria-label={label}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className={[styles.modelSelect, className].filter(Boolean).join(' ')}
    >
      <option value="">{placeholder}</option>
      {value && !known.has(value) && <option value={value}>{value}</option>}
      {grouped.map(([prov, models]) => (
        <optgroup key={prov} label={prov === PRIMARY_PROVIDER ? 'Primary provider' : prov}>
          {Array.from(new Set(models))
            .sort()
            .map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
        </optgroup>
      ))}
    </select>
  );
}

// ---- Provider card ----

function ProviderCard({
  provider,
  onEdit,
  onRemove,
}: {
  provider: ProviderEntry;
  onEdit: (p: ProviderEntry) => void;
  onRemove: (name: string) => void;
}) {
  const [status, setStatus] = useState<boolean | null>(null);
  const [detail, setDetail] = useState<string | undefined>(undefined);
  const [testing, setTesting] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const confirmTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (confirmTimerRef.current) clearTimeout(confirmTimerRef.current);
    },
    [],
  );

  const isPrimary = provider.name === PRIMARY_PROVIDER;
  const noKey = NO_KEY_KINDS.has(provider.kind);
  const displayName = isPrimary
    ? (PROVIDER_KINDS.find((kind) => kind.value === provider.kind)?.label ?? provider.kind)
    : provider.name;

  async function handleTest() {
    setTesting(true);
    setDetail(undefined);
    const r = await testConnection(provider.name);
    setStatus(r.ok);
    if (!r.ok) setDetail(r.detail);
    setTesting(false);
  }

  // Removing a provider is destructive with no undo: arm on first click,
  // require a second click (or Escape/blur, or a 4s timeout) to confirm.
  function handleRemoveClick() {
    if (!confirmRemove) {
      setConfirmRemove(true);
      confirmTimerRef.current = setTimeout(() => setConfirmRemove(false), 4000);
      return;
    }
    if (confirmTimerRef.current) clearTimeout(confirmTimerRef.current);
    setConfirmRemove(false);
    onRemove(provider.name);
  }
  function handleRemoveBlur() {
    setConfirmRemove(false);
  }
  function handleRemoveKeyDown(e: React.KeyboardEvent<HTMLButtonElement>) {
    if (e.key === 'Escape' && confirmRemove) {
      e.stopPropagation();
      setConfirmRemove(false);
    }
  }

  // Resolve the status line: testing → connected/failed → needs-key → idle.
  let dotColor = 'var(--hachi-line)';
  let statusText = 'Not tested';
  let statusColor = 'var(--hachi-muted)';
  if (testing) {
    dotColor = 'var(--hachi-working)';
    statusText = 'Testing…';
    statusColor = 'var(--hachi-working-fg)';
  } else if (status === true) {
    dotColor = 'var(--hachi-success)';
    statusText = 'Connected';
    statusColor = 'var(--hachi-success-fg)';
  } else if (status === false) {
    dotColor = 'var(--hachi-danger)';
    statusText = 'Connection failed';
    statusColor = 'var(--hachi-danger-fg)';
  } else if (!provider.configured && !noKey) {
    dotColor = 'var(--hachi-working)';
    statusText = 'Needs API key';
    statusColor = 'var(--hachi-working-fg)';
  } else if (noKey) {
    statusText = 'Local';
  }

  return (
    <div className={styles.card}>
      <div className={styles.cardHeader}>
        <span className={styles.logoTile}>
          <ProviderLogo kind={provider.kind} size={20} />
        </span>
        <span className={styles.cardName} title={displayName}>
          {displayName}
        </span>
        {isPrimary ? (
          <span className={styles.primaryBadge}>Primary</span>
        ) : (
          <span className={styles.kindTag}>{provider.kind}</span>
        )}
      </div>

      <div className={styles.statusLine}>
        <span className={styles.statusDot} style={{ background: dotColor }} />
        <output className={styles.statusText} style={{ color: statusColor }}>
          {statusText}
        </output>
      </div>

      <div
        className={styles.endpointLine}
        title={provider.base_url ? `${provider.model} · ${provider.base_url}` : provider.model}
      >
        {provider.model && <span className={styles.modelName}>{provider.model}</span>}
        {provider.base_url && (
          <>
            {provider.model && <span className={styles.endpointSeparator}>·</span>}
            <span className={styles.baseUrl}>{provider.base_url}</span>
          </>
        )}
      </div>

      {status === false && detail && (
        <div className={styles.errorDetail} title={detail}>
          {detail}
        </div>
      )}

      <div className={styles.cardActions}>
        <button
          type="button"
          className={styles.actionButton}
          disabled={testing}
          onClick={() => void handleTest()}
        >
          <Icon name="zap" size={12} />
          Test
        </button>
        <button type="button" className={styles.actionButton} onClick={() => onEdit(provider)}>
          <Icon name="pencil" size={12} />
          Edit
        </button>
        {!isPrimary && (
          <button
            type="button"
            className={`${styles.actionButton} ${styles.removeButton}`}
            data-confirm={confirmRemove}
            aria-label={confirmRemove ? `Confirm remove ${displayName}` : `Remove ${displayName}`}
            title={confirmRemove ? 'Click again to confirm removal' : 'Remove provider'}
            onClick={handleRemoveClick}
            onBlur={handleRemoveBlur}
            onKeyDown={handleRemoveKeyDown}
          >
            <Icon name="trash" size={12} />
            {confirmRemove && <span>Remove?</span>}
          </button>
        )}
      </div>
    </div>
  );
}

// ---- Routing panel ----

function RoutingPanel({
  routing,
  allModels,
  onSave,
}: {
  routing: RoutingResponse;
  allModels: Record<string, string[]>;
  onSave: (defaultModel: string, caps: CapabilityModels) => Promise<RoutingResponse>;
}) {
  const defaultModelId = useId();
  const [defaultModel, setDefaultModel] = useState(routing.default_model);
  const [caps, setCaps] = useState<CapabilityModels>(() => modelsByCapability(routing));
  const [saving, setSaving] = useState(false);
  const [toast, setToast] = useState<{ msg: string; type: 'success' | 'error' } | null>(null);

  function setCapModel(name: string, model: string) {
    setCaps((prev) => ({ ...prev, [name]: model ? [model] : [] }));
  }

  function changeDefaultModel(next: string) {
    const previous = defaultModel;
    setDefaultModel(next);
    if (!next) return;
    setCaps((prev) => {
      const updated: Record<string, string[]> = {};
      for (const [name, models] of Object.entries(prev)) {
        updated[name] = models.length === 1 && models[0] === previous ? [next] : models;
      }
      return updated;
    });
  }

  async function handleSave() {
    setSaving(true);
    setToast(null);
    try {
      const saved = await onSave(defaultModel, caps);
      setDefaultModel(saved.default_model);
      setCaps(modelsByCapability(saved));
      setToast({ msg: 'Routing saved', type: 'success' });
    } catch (e: unknown) {
      setToast({ msg: e instanceof Error ? e.message : 'Save failed', type: 'error' });
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className={panelStyles.card}>
      <h2 className={styles.routingTitle}>Routing</h2>

      <div className={styles.defaultModelField}>
        <label htmlFor={defaultModelId} className={panelStyles.label}>
          Default model
        </label>
        <ModelSelect
          id={defaultModelId}
          value={defaultModel}
          onChange={changeDefaultModel}
          allModels={allModels}
          placeholder="Keep current"
          className={styles.modelSelectTall}
        />
        <div className={styles.defaultModelHint}>
          Used for everything unless a task below overrides it.
        </div>
      </div>

      {routing.capabilities.length > 0 && (
        <>
          <div className={styles.overridesIntro}>Use a different model for…</div>
          <div className={styles.overrideList}>
            {routing.capabilities.map((row, idx) => {
              const isStub = STUB_CAPABILITIES.has(row.name);
              const meta = capMeta(row.name);
              const isLast = idx === routing.capabilities.length - 1;
              return (
                <div
                  key={row.name}
                  className={[
                    styles.overrideRow,
                    isStub ? styles.overrideRowStub : styles.overrideRowLive,
                  ]
                    .filter(Boolean)
                    .join(' ')}
                  style={{ borderBottom: isLast ? undefined : '0.5px solid var(--hachi-line)' }}
                  title={
                    isStub
                      ? 'Not configurable yet. Routing for this capability is not implemented.'
                      : undefined
                  }
                >
                  <span className={styles.overrideIcon}>
                    <Icon name={meta.icon} size={17} />
                  </span>
                  <div className={styles.overrideText}>
                    <div className={styles.overrideLabel}>{row.label}</div>
                    {isStub ? (
                      <div className={styles.overrideStubHint}>not configurable yet</div>
                    ) : (
                      meta.desc && <div className={styles.overrideDesc}>{meta.desc}</div>
                    )}
                  </div>
                  <div className={styles.overrideControl}>
                    {isStub ? (
                      <div className={styles.overrideUnavailable} aria-disabled="true">
                        Not available
                      </div>
                    ) : (
                      <ModelSelect
                        label={row.label}
                        value={caps[row.name]?.[0] ?? ''}
                        onChange={(m) => setCapModel(row.name, m)}
                        allModels={allModels}
                        placeholder="Use default"
                      />
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </>
      )}

      {toast && <Banner message={toast.msg} type={toast.type} />}

      <div className={styles.routingFooter}>
        <button
          type="button"
          onClick={() => void handleSave()}
          disabled={saving}
          className={[styles.saveButton, saving ? styles.saveButtonSaving : styles.saveButtonIdle]
            .filter(Boolean)
            .join(' ')}
        >
          {saving ? 'Saving…' : 'Save routing'}
        </button>
      </div>
    </div>
  );
}

// ---- Main panel ----

type DialogState = { mode: 'add' } | { mode: 'edit'; provider: ProviderEntry } | null;

export default function ProviderSettings() {
  const showToast = useStore((s) => s.showToast);
  const [providers, setProviders] = useState<ProviderEntry[]>([]);
  const [routing, setRoutingState] = useState<RoutingResponse | null>(null);
  const [allModels, setAllModels] = useState<Record<string, string[]>>({});
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [dialog, setDialog] = useState<DialogState>(null);

  // Counter for stable header-row ids when seeding the edit form.
  const editHeaderIdRef = useRef(0);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError('');
    try {
      const [pResp, rResp, mResp] = await Promise.all([
        getProviders(),
        getRouting(),
        listAllModels(),
      ]);
      setProviders(pResp?.providers ?? []);
      setRoutingState(rResp ? { ...rResp, capabilities: rResp.capabilities ?? [] } : null);
      setAllModels(mResp ?? {});
    } catch (e: unknown) {
      if (isNetworkError(e)) setLoadError(ENGINE_UNREACHABLE);
      else setLoadError(e instanceof Error ? e.message : 'Failed to load provider config');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleSaveProvider(name: string, spec: ProviderSpec) {
    if (dialog?.mode === 'edit') {
      const entry = await updateProvider(name, spec);
      setProviders((prev) => prev.map((p) => (p.name === name ? entry : p)));
      showToast('Provider updated', 'success');
    } else {
      const entry = await addProvider(name, spec);
      setProviders((prev) => [...prev, entry]);
      showToast('Provider added', 'success');
    }
    void load();
  }

  async function handleRemove(name: string) {
    try {
      await removeProvider(name);
      setProviders((prev) => prev.filter((p) => p.name !== name));
      showToast('Provider removed', 'success');
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : 'Remove failed', 'blocked');
      return;
    }
    void load(); // The gateway also took its models out of the routing.
  }

  async function handleSaveRouting(defaultModel: string, models: CapabilityModels) {
    const current = await getRouting();
    const wanted = applyRoutingChanges(routing ?? current, { defaultModel, models }, current);
    const saved = await setRouting(wanted.defaultModel, wanted.models);
    setRoutingState(saved);
    return saved;
  }

  function providerToInitial(p: ProviderEntry): ProviderFormInitial {
    return {
      name: p.name,
      kind: p.kind,
      model: p.model,
      base_url: p.base_url ?? '',
      allowed_models_raw: (p.allowed_models ?? []).join(', '),
      headers: Object.entries(p.headers ?? {}).map(([key, value]) => {
        editHeaderIdRef.current += 1;
        return { id: String(editHeaderIdRef.current), key, value };
      }),
    };
  }

  const addCardStyle: React.CSSProperties = {
    border: '1px dashed var(--hachi-line)',
    borderRadius: 13,
    padding: 14,
    minHeight: 92,
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 7,
    color: 'var(--hachi-trust)',
    background: 'transparent',
    cursor: 'pointer',
    font: '500 13px var(--font-body)',
  };

  return (
    <div>
      <PageHeader
        title="Models"
        intro="Connect providers and pick which model handles each kind of task."
      />

      {loading ? (
        <div className={styles.loadingCard}>Loading…</div>
      ) : loadError ? (
        <div className={panelStyles.card}>
          <Banner message={loadError} type="error" />
          <div className={styles.retryRow}>
            <button type="button" onClick={() => void load()} className={styles.retryButton}>
              Retry
            </button>
          </div>
        </div>
      ) : (
        <div className={styles.sections}>
          {/* Providers */}
          <div>
            <div className={styles.providersHeader}>
              <h2 className={styles.providersTitle}>Providers</h2>
              <span className={styles.providersCount}>
                {providers.length ? `${providers.length} total` : 'None yet'}
              </span>
            </div>
            <div className={styles.providerGrid}>
              {providers.map((p) => (
                <ProviderCard
                  key={p.name}
                  provider={p}
                  onEdit={(prov) => setDialog({ mode: 'edit', provider: prov })}
                  onRemove={(name) => void handleRemove(name)}
                />
              ))}
              <button type="button" style={addCardStyle} onClick={() => setDialog({ mode: 'add' })}>
                <Icon name="plus" size={15} />
                Add provider
              </button>
            </div>
          </div>

          {/* Routing */}
          {routing && (
            <RoutingPanel routing={routing} allModels={allModels} onSave={handleSaveRouting} />
          )}
        </div>
      )}

      {dialog && (
        <AddProviderDialog
          isEditing={dialog.mode === 'edit'}
          initial={dialog.mode === 'edit' ? providerToInitial(dialog.provider) : undefined}
          takenNames={providers.map((p) => p.name)}
          onSave={handleSaveProvider}
          onClose={() => setDialog(null)}
        />
      )}
    </div>
  );
}
