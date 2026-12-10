// AddProviderDialog: guided add/edit flow for an AI provider.
//
// Add mode: pick a service from a tile grid, then only the fields it needs are
// shown. Known providers get their API base URL pre-filled. A "Test connection"
// button probes the gateway (which calls the provider server-side) to verify the
// key AND fetch the real model list, so the default-model field becomes a picker
// instead of a guess that 404s. Allowed-models and custom headers live under
// "Advanced". Edit mode: kind + name are locked; Test reuses the stored key.
//
// Submit delegates to the parent via onSave(name, spec), the same contract the
// previous inline form used.

import type React from 'react';
import { useState, useRef } from 'react';
import { Icon } from '../../../components/icons/Icon';
import { Modal } from '../../../components/ui/Modal';
import { Button } from '../../../components/ui/Button';
import { probeProvider, type ProviderSpec } from '../data';
import styles from './AddProviderDialog.module.css';
import panelStyles from './panel.module.css';

interface ProviderKind {
  value: string;
  label: string;
  monogram: string;
  brand: string;
  needsBase: boolean;
  needsKey: boolean;
  headers: boolean;
  modelPlaceholder: string;
  defaultBaseUrl: string;
}

export const PROVIDER_KINDS: ProviderKind[] = [
  {
    value: 'anthropic',
    label: 'Anthropic',
    monogram: 'A',
    brand: '#D97757',
    needsBase: false,
    needsKey: true,
    headers: false,
    modelPlaceholder: 'claude-haiku-4-5',
    defaultBaseUrl: '',
  },
  {
    value: 'openai-compatible',
    label: 'OpenAI / compatible',
    monogram: 'AI',
    brand: '#10A37F',
    needsBase: true,
    needsKey: true,
    headers: true,
    modelPlaceholder: 'gpt-4o-mini',
    defaultBaseUrl: 'https://api.openai.com/v1',
  },
  {
    value: 'openrouter',
    label: 'OpenRouter',
    monogram: 'OR',
    brand: '#6467F2',
    needsBase: false,
    needsKey: true,
    headers: true,
    modelPlaceholder: 'anthropic/claude-3.5-sonnet',
    defaultBaseUrl: '',
  },
  {
    value: 'groq',
    label: 'Groq',
    monogram: 'G',
    brand: '#F55036',
    needsBase: false,
    needsKey: true,
    headers: true,
    modelPlaceholder: 'llama-3.1-70b-versatile',
    defaultBaseUrl: '',
  },
  {
    value: 'together',
    label: 'Together AI',
    monogram: 'T',
    brand: '#1C66FF',
    needsBase: false,
    needsKey: true,
    headers: true,
    modelPlaceholder: 'meta-llama/Llama-3-70b',
    defaultBaseUrl: '',
  },
  {
    value: 'deepseek',
    label: 'DeepSeek',
    monogram: 'DS',
    brand: '#4D6BFE',
    needsBase: false,
    needsKey: true,
    headers: true,
    modelPlaceholder: 'deepseek-chat',
    defaultBaseUrl: '',
  },
  {
    value: 'ollama',
    label: 'Ollama (local)',
    monogram: 'OL',
    brand: '#475569',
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

/** Brand-colored logo tile for a provider kind, shared by the dialog + cards. */
export function providerVisual(kind: string): { monogram: string; bg: string; fg: string } {
  const pk = PROVIDER_KINDS.find((k) => k.value === kind);
  if (pk) return { monogram: pk.monogram, bg: pk.brand, fg: '#fff' };
  return {
    monogram: kind.slice(0, 2).toUpperCase(),
    bg: 'var(--hachi-cream)',
    fg: 'var(--hachi-muted)',
  };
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
  onSave,
  onClose,
}: {
  isEditing: boolean;
  initial?: ProviderFormInitial;
  onSave: (name: string, spec: ProviderSpec) => Promise<void>;
  onClose: () => void;
}) {
  const headerIdRef = useRef(0);

  const [name, setName] = useState(initial?.name ?? 'anthropic');
  const [kind, setKind] = useState(initial?.kind ?? 'anthropic');
  const [model, setModel] = useState(initial?.model ?? '');
  const [baseUrl, setBaseUrl] = useState(initial?.base_url ?? '');
  const [apiKey, setApiKey] = useState('');
  const [showApiKey, setShowApiKey] = useState(false);
  const [allowedRaw, setAllowedRaw] = useState(initial?.allowed_models_raw ?? '');
  const [headers, setHeaders] = useState<HeaderRow[]>(initial?.headers ?? []);
  const [nameAuto, setNameAuto] = useState(!isEditing); // name tracks kind until edited
  const [baseAuto, setBaseAuto] = useState(!isEditing); // base url tracks kind until edited
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  // Probe (test connection + model listing) state
  const [probing, setProbing] = useState(false);
  const [probeResult, setProbeResult] = useState<{ ok: boolean; detail: string } | null>(null);
  const [models, setModels] = useState<string[]>([]);
  const [manualModel, setManualModel] = useState(false);

  const meta = kindOf(kind);

  function selectKind(value: string) {
    const next = kindOf(value);
    setKind(value);
    if (nameAuto) setName(value);
    if (baseAuto) setBaseUrl(next.defaultBaseUrl);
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

  const linkBtn: React.CSSProperties = {
    alignSelf: 'flex-start',
    background: 'transparent',
    border: 'none',
    color: 'var(--hachi-trust)',
    cursor: 'pointer',
    font: '500 12px var(--font-body)',
    padding: 0,
    marginTop: 6,
  };

  return (
    <Modal onClose={onClose} titleId="add-provider-title" dirtyGuard={!!apiKey} width={500}>
      {/* Header */}
      <div className={styles.header}>
        <div>
          <h2 id="add-provider-title" className={styles.title}>
            {isEditing ? `Edit ${name}` : 'Add a provider'}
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
        {!isEditing && (
          <div className={styles.kindPicker}>
            <div className={styles.kindGrid}>
              {PROVIDER_KINDS.map((pk) => {
                const sel = pk.value === kind;
                return (
                  <button
                    key={pk.value}
                    type="button"
                    onClick={() => selectKind(pk.value)}
                    className={[
                      styles.kindOption,
                      sel ? styles.kindOptionSelected : styles.kindOptionUnselected,
                    ]
                      .filter(Boolean)
                      .join(' ')}
                    style={{
                      borderRadius: 10,
                      border: `1px solid ${sel ? 'var(--hachi-brand)' : 'var(--hachi-line)'}`,
                    }}
                  >
                    <span
                      className={[
                        styles.monogram,
                        pk.monogram.length > 1 ? styles.monogramMulti : styles.monogramSingle,
                      ]
                        .filter(Boolean)
                        .join(' ')}
                      style={{ background: pk.brand }}
                    >
                      {pk.monogram}
                    </span>
                    <span
                      className={[
                        styles.kindLabel,
                        sel ? styles.kindLabelSelected : styles.kindLabelUnselected,
                      ]
                        .filter(Boolean)
                        .join(' ')}
                    >
                      {pk.label}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        )}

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
              value={name}
              disabled={isEditing}
              onChange={(e) => {
                setName(e.target.value);
                setNameAuto(false);
              }}
              placeholder="e.g. my-openrouter"
            />
          </div>

          {/* Base URL */}
          {meta.needsBase && (
            <div>
              <label className={panelStyles.label} htmlFor="provider-base-url">
                Base URL
              </label>
              <input
                id="provider-base-url"
                className={panelStyles.input}
                value={baseUrl}
                onChange={(e) => {
                  setBaseUrl(e.target.value);
                  setBaseAuto(false);
                }}
                placeholder={meta.defaultBaseUrl}
              />
            </div>
          )}

          {/* API key */}
          {meta.needsKey && (
            <div>
              <label className={panelStyles.label} htmlFor="provider-api-key">
                API key{isEditing ? ' (leave blank to keep existing)' : ''}
              </label>
              <div className={styles.keyField}>
                <input
                  id="provider-api-key"
                  type={showApiKey ? 'text' : 'password'}
                  className={styles.keyInput}
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder={isEditing ? '••••••••' : 'sk-…'}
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
          <div className={styles.testRow}>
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
                <button type="button" style={linkBtn} onClick={() => setManualModel(true)}>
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
                  <button type="button" style={linkBtn} onClick={() => setManualModel(false)}>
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
                  placeholder="e.g. claude-haiku-4-5, claude-sonnet-4-6"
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
                          ×
                        </button>
                      </div>
                    ))}
                    <button type="button" onClick={addHeader} className={styles.addHeaderButton}>
                      + Add header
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
