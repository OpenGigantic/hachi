import { describe, expect, it } from 'vitest';

import { extractMcpSecrets, looksLikeMcpSecretKey } from './mcpData';

// ---- BB-18: transparent MCP secret extraction ----
describe('extractMcpSecrets: transparent secret handling', () => {
  it('detects secret-looking keys', () => {
    expect(looksLikeMcpSecretKey('CONTEXT7_API_KEY')).toBe(true);
    expect(looksLikeMcpSecretKey('Authorization')).toBe(true);
    expect(looksLikeMcpSecretKey('X-API-Token')).toBe(true);
    expect(looksLikeMcpSecretKey('REGION')).toBe(false);
    expect(looksLikeMcpSecretKey('BASE_URL')).toBe(false);
  });

  it('rewrites a secret-looking raw value to a secret:<name> ref + queues the secret', () => {
    const { sanitized, secrets } = extractMcpSecrets('context7', 'env', {
      CONTEXT7_API_KEY: 'ctx7-raw-value',
    });
    expect(sanitized.CONTEXT7_API_KEY).toBe('secret:mcp_context7_env_CONTEXT7_API_KEY');
    expect(secrets).toEqual([
      { name: 'mcp_context7_env_CONTEXT7_API_KEY', value: 'ctx7-raw-value' },
    ]);
  });

  it('sanitizes header keys into the gateway secret-name charset', () => {
    const { sanitized, secrets } = extractMcpSecrets('ctx', 'header', {
      'X-Api-Key': 'abc',
    });
    // The "-" in the header key must be coerced to match ^[\w.\-]+$.
    expect(secrets[0].name).toMatch(/^[\w.-]+$/);
    expect(sanitized['X-Api-Key']).toBe(`secret:${secrets[0].name}`);
  });

  it('passes non-secret keys through untouched', () => {
    const { sanitized, secrets } = extractMcpSecrets('s', 'env', { REGION: 'us-east-1' });
    expect(sanitized).toEqual({ REGION: 'us-east-1' });
    expect(secrets).toEqual([]);
  });

  it('leaves an existing secret:<name> reference untouched', () => {
    const { sanitized, secrets } = extractMcpSecrets('s', 'env', {
      API_KEY: 'secret:my_existing_cred',
    });
    expect(sanitized.API_KEY).toBe('secret:my_existing_cred');
    expect(secrets).toEqual([]);
  });

  it('does not store an empty value', () => {
    const { sanitized, secrets } = extractMcpSecrets('s', 'env', { API_KEY: '' });
    expect(secrets).toEqual([]);
    expect(sanitized.API_KEY).toBe('');
  });
});
