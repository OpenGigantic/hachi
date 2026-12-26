// AddProviderDialog: guided add/edit flow for an AI provider.
//
// Add mode: pick a service from a tile grid, then only the fields it needs are
// shown. Known providers get their API base URL pre-filled. A "Test connection"
// button probes the gateway (which calls the provider server-side) to verify the
// key AND fetch the real model list, so the default-model field becomes a picker
// instead of a guess that 404s. Allowed-models and custom headers live under
// "Advanced". Edit mode: name is locked, kind can be switched; Test reuses the stored key.
// The address, key, headers, and models belong to one service, so another one starts
// without them, and the saved ones come back with the saved service.
//
// Submit delegates to the parent via onSave(name, spec), the same contract the
// previous inline form used.

import { useRef, useState } from 'react';
import { Icon } from '../../../components/icons/Icon';
import { ProviderLogo } from '../../../components/icons/ProviderLogo';
import { Button } from '../../../components/ui/Button';
import { Modal } from '../../../components/ui/Modal';
import { type ProviderSpec, probeProvider } from '../data';
import styles from './AddProviderDialog.module.css';
import panelStyles from './panel.module.css';

interface ProviderKind {
  value: string;
  label: string;
  needsBase: boolean;
  needsKey: boolean;
  headers: boolean;
  modelPlaceholder: string;
  defaultBaseUrl: string;
}

export const PRIMARY_PROVIDER = '__primary__';

export const PROVIDER_KINDS: ProviderKind[] = [
  {
    value: 'anthropic',
    label: 'Anthropic',
    needsBase: false,
    needsKey: true,
    headers: false,
    modelPlaceholder: 'claude-haiku-5-5',
    defaultBaseUrl: '',
  },
  {
    value: 'openai-compatible',
    label: 'OpenAI / compatible',
    needsBase: true,
    needsKey: true,
    headers: true,
    modelPlaceholder: 'gpt-6-luna',
    defaultBaseUrl: 'https://api.openai.com/v1',
  },
  {
    value: 'openrouter',
    label: 'OpenRouter',
    needsBase: false,
    needsKey: true,
    headers: true,
    modelPlaceholder: 'openai/gpt-6-luna',
    defaultBaseUrl: '',
  },
  {
    value: 'groq',
    label: 'Groq',
    needsBase: false,
    needsKey: true,
    headers: true,
    modelPlaceholder: 'openai/gpt-oss-120b',
    defaultBaseUrl: '',
  },
  {
    value: 'together',
    label: 'Together AI',
    needsBase: false,
    needsKey: true,
    headers: true,
    modelPlaceholder: 'meta-models/Muse-Glimmer-30B',
    defaultBaseUrl: '',
  },
  {
    value: 'deepseek',
    label: 'DeepSeek',
    needsBase: false,
    needsKey: true,
    headers: true,
    modelPlaceholder: 'deepseek-flash',
    defaultBaseUrl: '',
  },
  {
    value: 'gemini',
    label: 'Gemini',
    needsBase: false,
    needsKey: true,
    headers: false,
    modelPlaceholder: 'gemini-3.5-flash-lite',
    defaultBaseUrl: '',
  },
  {
    value: 'ollama',
    label: 'Ollama (local)',
    needsBase: true,
    needsKey: false,
    headers: false,
    modelPlaceholder: 'llama3.1:8b',
    defaultBaseUrl: 'http://localhost:11434',
  },
];

function kindOf(value: string): ProviderKind {
  return PROVIDER_KINDS.find((k) => k.value === value) ?? PROVIDER_KINDS[0];
}

/** The service's name, with a number when a provider has it already. */
function suggestName(kind: string, takenNames: string[]): string {
  let name = kind;
  for (let n = 2; takenNames.includes(name); n += 1) name = `${kind}-${n}`;
  return name;
}

interface HeaderRow {
  id: string;
  key: string;
  value: string;
}

export interface ProviderFormInitial {
  name?: string;
  kind?: string;
  model?: string;
  base_url?: string;
  allowed_models_raw?: string;
  headers?: HeaderRow[];
}

export function AddProviderDialog({
  isEditing,
  initial,
  takenNames = [],
  onSave,
  onClose,
}: {
  isEditing: boolean;
  initial?: ProviderFormInitial;
  takenNames?: string[];
  onSave: (name: string, spec: ProviderSpec) => Promise<void>;
  onClose: () => void;
}) {
  const headerIdRef = useRef(0);

  const [name, setName] = useState(initial?.name ?? suggestName('anthropic', takenNames));
  const [kind, setKind] = useState(initial?.kind ?? 'anthropic');
  const [model, setModel] = useState(initial?.model ?? '');
  const [baseUrl, setBaseUrl] = useState(initial?.base_url ?? '');
  const [apiKey, setApiKey] = useState('');
  const [showApiKey, setShowApiKey] = useState(false);
  const [allowedRaw, setAllowedRaw] = useState(initial?.allowed_models_raw ?? '');
  const [headers, setHeaders] = useState<HeaderRow[]>(initial?.headers ?? []);
  const [nameAuto, setNameAuto] = useState(!isEditing); // name tracks kind until edited
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  // Probe (test connection + model listing) state
  const [probing, setProbing] = useState(false);
  const [probeResult, setProbeResult] = useState<{ ok: boolean; detail: string } | null>(null);
  const [models, setModels] = useState<string[]>([]);
  const [manualModel, setManualModel] = useState(false);

  const meta = kindOf(kind);
  const isSavedKind = isEditing && kind === initial?.kind;
  // A saved address counts for chats even when the service usually has its own.
  const showsBase = meta.needsBase || (isSavedKind && !!initial?.base_url);

  function selectKind(value: string) {
    if (value !== kind) {
      const saved = value === initial?.kind ? initial : undefined;
      setKind(value);
      setBaseUrl(saved?.base_url ?? kindOf(value).defaultBaseUrl);
      setModel(saved?.model ?? '');
      setAllowedRaw(saved?.allowed_models_raw ?? '');
      setHeaders(saved?.headers ?? []);
      setApiKey('');
    }
    if (nameAuto) setName(suggestName(value, takenNames));
    // Target changed, so any earlier probe result no longer applies.
    setModels([]);
    setProbeResult(null);
    setManualModel(false);
    setError('');
  }

  function buildHeaderMap(): Record<string, string> {
    const map: Record<string, string> = {};
    for (const row of headers) if (row.key.trim()) map[row.key.trim()] = row.value;
    return map;
  }

  function addHeader() {
    headerIdRef.current += 1;
    setHeaders((h) => [...h, { id: String(headerIdRef.current), key: '', value: '' }]);
  }
  function setHeader(id: string, field: 'key' | 'value', val: string) {
    setHeaders((h) => h.map((r) => (r.id === id ? { ...r, [field]: val } : r)));
  }
  function removeHeader(id: string) {
    setHeaders((h) => h.filter((r) => r.id !== id));
  }

  async function handleTest() {
    setProbing(true);
    setProbeResult(null);
    const res = await probeProvider({
      name: name.trim() || undefined,
      kind,
      base_url: baseUrl.trim() || null,
      api_key: apiKey || undefined,
      headers: buildHeaderMap(),
    });
    setProbing(false);
    setProbeResult({ ok: res.ok, detail: res.detail });
    if (res.models.length > 0) {
      setModels(res.models);
      setManualModel(false);
    }
  }

  async function handleSubmit() {
    if (!name.trim()) return setError('Give this connection a name.');
    if (meta.needsBase && !baseUrl.trim()) return setError('This provider needs a base URL.');

    const spec: ProviderSpec = {
      kind,
      model: model.trim(),
      base_url: baseUrl.trim() || null,
      allowed_models: allowedRaw
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean),
      headers: buildHeaderMap(),
      api_key: apiKey || undefined,
    };

    setSaving(true);
    setError('');
    try {
      await onSave(name.trim(), spec);
      onClose();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Could not save this provider.');
    } finally {
      setSaving(false);
    }
  }

  const showModelSelect = models.length > 0 && !manualModel;
  const isPrimary = isEditing && name === PRIMARY_PROVIDER;

  return (
    <Modal onClose={onClose} titleId="add-provider-title" dirtyGuard={!!apiKey} width={500}>
      {/* Header */}
      <div className={styles.header}>
        <div>
          <h2 id="add-provider-title" className={styles.title}>
            {isPrimary ? 'Edit primary provider' : isEditing ? `Edit ${name}` : 'Add a provider'}
          </h2>
          {!isEditing && (
            <div className={styles.subtitle}>
              Pick a service. Hachi only asks for what it needs.
            </div>
          )}
        </div>
        <div className={styles.headerSpacer} />
        <button type="button" onClick={onClose} aria-label="Close" className={styles.closeButton}>
          <Icon name="x" size={16} />
        </button>
      </div>

      {/* Body */}
      <div className={styles.body}>
        <div className={styles.kindPicker}>
          <div className={styles.kindGrid}>
            {PROVIDER_KINDS.map((pk) => (
              <button
                key={pk.value}
                type="button"
                onClick={() => selectKind(pk.value)}
                aria-pressed={pk.value === kind}
                className={styles.kindOption}
              >
                <span className={styles.logoTile}>
                  <ProviderLogo kind={pk.value} size={18} />
                </span>
                <span className={styles.kindLabel}>{pk.label}</span>
              </button>
            ))}
          </div>
        </div>

        <div className={styles.fields}>
          {/* Name */}
          <div>
            <label className={panelStyles.label} htmlFor="provider-name">
              Name
            </label>
            <input
              id="provider-name"
              className={[
                styles.nameInput,
                isEditing ? styles.nameInputLocked : styles.nameInputEditable,
              ]
                .filter(Boolean)
                .join(' ')}
              value={isPrimary ? 'Primary provider' : name}
              disabled={isEditing}
              onChange={(e) => {
                setName(e.target.value);
                setNameAuto(false);
              }}
              placeholder="e.g. my-openrouter"
            />
          </div>

          {/* Base URL */}
          {showsBase && (
            <div>
              <label className={panelStyles.label} htmlFor="provider-base-url">
                Base URL
              </label>
              <input
                id="provider-base-url"
                className={panelStyles.input}
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder={meta.defaultBaseUrl}
              />
            </div>
          )}

          {/* API key */}
          {meta.needsKey && (
            <div>
              <label className={panelStyles.label} htmlFor="provider-api-key">
                API key{isSavedKind ? ' (leave blank to keep it, unless the address changes)' : ''}
              </label>
              <div className={styles.keyField}>
                <input
                  id="provider-api-key"
                  type={showApiKey ? 'text' : 'password'}
                  className={styles.keyInput}
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder={isSavedKind ? '••••••••' : 'sk-…'}
                  autoComplete="new-password"
                />
                <button
                  type="button"
                  onClick={() => setShowApiKey((v) => !v)}
                  aria-label={showApiKey ? 'Hide API key' : 'Show API key'}
                  className={styles.revealKeyButton}
                >
                  <Icon name={showApiKey ? 'eye-off' : 'eye'} size={14} />
                </button>
              </div>
              <div className={styles.keyHint}>Stored securely, never shown again.</div>
            </div>
          )}

          {/* Test connection */}
          <div className={styles.testRow} aria-live="polite">
            <button
              type="button"
              onClick={() => void handleTest()}
              disabled={probing}
              className={[
                styles.testButton,
                probing ? styles.testButtonBusy : styles.testButtonIdle,
              ]
                .filter(Boolean)
                .join(' ')}
            >
              <Icon name="zap" size={14} />
              {probing ? 'Testing…' : 'Test connection'}
            </button>
            {probeResult && (
              <span
                className={[
                  styles.probeResult,
                  probeResult.ok ? styles.probeResultOk : styles.probeResultError,
                ]
                  .filter(Boolean)
                  .join(' ')}
              >
                <Icon name={probeResult.ok ? 'circle-check' : 'circle-alert'} size={14} />
                {probeResult.detail}
              </span>
            )}
          </div>

          {/* Model */}
          <div>
            <label className={panelStyles.label} htmlFor="provider-model">
              Default model <span className={styles.optionalTag}>(optional)</span>
            </label>
            {showModelSelect ? (
              <>
                <select
                  id="provider-model"
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  className={styles.modelSelect}
                >
                  <option value="">Provider default</option>
                  {models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className={styles.modelToggle}
                  onClick={() => setManualModel(true)}
                >
                  Enter a model id manually
                </button>
              </>
            ) : (
              <>
                <input
                  id="provider-model"
                  className={panelStyles.input}
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  placeholder={meta.modelPlaceholder}
                />
                {models.length > 0 ? (
                  <button
                    type="button"
                    className={styles.modelToggle}
                    onClick={() => setManualModel(false)}
                  >
                    Pick from {models.length} available models
                  </button>
                ) : (
                  <div className={styles.modelHint}>
                    Leave blank to use the provider's default, or Test connection to pick from a
                    list.
                  </div>
                )}
              </>
            )}
          </div>

          {/* Advanced */}
          <button
            type="button"
            onClick={() => setAdvancedOpen((v) => !v)}
            aria-expanded={advancedOpen}
            className={styles.advancedToggle}
          >
            <Icon name={advancedOpen ? 'chevron-down' : 'chevron-right'} size={14} />
            Advanced
          </button>

          {advancedOpen && (
            <div className={styles.advancedFields}>
              <div>
                <label className={panelStyles.label} htmlFor="provider-allowed-models">
                  Allowed models (comma-separated, blank = all)
                </label>
                <input
                  id="provider-allowed-models"
                  className={panelStyles.input}
                  value={allowedRaw}
                  onChange={(e) => setAllowedRaw(e.target.value)}
                  placeholder="e.g. claude-haiku-5-5, claude-sonnet-5-6"
                />
              </div>

              {meta.headers && (
                <div>
                  <span className={panelStyles.label}>Custom HTTP headers (optional)</span>
                  <div className={styles.httpHeaderList}>
                    {headers.map((row) => (
                      <div key={row.id} className={styles.httpHeaderRow}>
                        <input
                          className={styles.httpHeaderKey}
                          value={row.key}
                          onChange={(e) => setHeader(row.id, 'key', e.target.value)}
                          placeholder="Header name"
                          aria-label="Header name"
                        />
                        <input
                          className={styles.httpHeaderValue}
                          value={row.value}
                          onChange={(e) => setHeader(row.id, 'value', e.target.value)}
                          placeholder="Value"
                          aria-label="Header value"
                        />
                        <button
                          type="button"
                          onClick={() => removeHeader(row.id)}
                          aria-label="Remove header"
                          className={styles.removeHeaderButton}
                        >
                          <Icon name="x" size={16} />
                        </button>
                      </div>
                    ))}
                    <button type="button" onClick={addHeader} className={styles.addHeaderButton}>
                      <Icon name="plus" size={16} />
                      Add header
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {error && <div className={styles.errorBanner}>{error}</div>}
        </div>
      </div>

      {/* Footer */}
      <div className={styles.footer}>
        <Button variant="secondary" onClick={onClose} style={{ flex: 1, height: 42 }}>
          Cancel
        </Button>
        <Button
          variant="primary"
          onClick={() => void handleSubmit()}
          loading={saving}
          style={{ flex: 1, height: 42 }}
        >
          {isEditing ? 'Save changes' : 'Add provider'}
        </Button>
      </div>
    </Modal>
  );
}
