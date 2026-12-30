import type { Dispatch } from 'react';
import dialog from './dialog.module.css';
import { PairEditor } from './PairEditor';
import type { McpFormAction, McpFormState } from './useMcpForm';

export type McpRemoteFieldsProps = {
  state: McpFormState;
  dispatch: Dispatch<McpFormAction>;
};

/** The fields of the SSE and HTTP transports. */
export function McpRemoteFields({ state, dispatch }: McpRemoteFieldsProps) {
  const { fieldErrors, submitting } = state;
  return (
    <>
      <div className={dialog.field}>
        <label htmlFor="mcp-url" className={dialog.label}>
          URL{' '}
          <span aria-hidden="true" className={dialog.required}>
            *
          </span>
        </label>
        <input
          id="mcp-url"
          type="url"
          value={state.url}
          onChange={(e) => dispatch({ type: 'set_text', field: 'url', value: e.target.value })}
          placeholder={
            state.transport === 'sse'
              ? 'e.g. https://mcp.example.com/sse'
              : 'e.g. https://mcp.example.com/mcp'
          }
          disabled={submitting}
          aria-invalid={!!fieldErrors.url}
          aria-describedby={fieldErrors.url ? 'mcp-url-error' : undefined}
          className={[dialog.input, dialog.mono].filter(Boolean).join(' ')}
          autoComplete="off"
          spellCheck={false}
        />
        {fieldErrors.url && (
          <span id="mcp-url-error" className={dialog.error} role="alert">
            {fieldErrors.url}
          </span>
        )}
      </div>

      <PairEditor
        title="Request headers (optional)"
        hint="e.g. Authorization header for private endpoints."
        pairs={state.headers}
        separator=": "
        keyText={state.headerKey}
        valueText={state.headerVal}
        keyPlaceholder="Header-Name"
        keyLabel="Request header name"
        valueLabel="Request header value"
        addLabel="Add header"
        removeLabel="Remove header"
        disabled={submitting}
        onKeyText={(value) => dispatch({ type: 'set_text', field: 'headerKey', value })}
        onValueText={(value) => dispatch({ type: 'set_text', field: 'headerVal', value })}
        onAdd={() => dispatch({ type: 'add_header' })}
        onRemove={(key) => dispatch({ type: 'remove_header', key })}
      />
    </>
  );
}
