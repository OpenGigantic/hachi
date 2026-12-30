import type { Dispatch } from 'react';
import { ALLOWED_MCP_COMMANDS } from '../mcpData';
import dialog from './dialog.module.css';
import styles from './AddMcpDialog.module.css';
import { PairEditor } from './PairEditor';
import type { McpFormAction, McpFormState } from './useMcpForm';

export type McpStdioFieldsProps = {
  state: McpFormState;
  dispatch: Dispatch<McpFormAction>;
  onAddEnv: () => void;
};

export function McpStdioFields({ state, dispatch, onAddEnv }: McpStdioFieldsProps) {
  const { fieldErrors, submitting } = state;
  return (
    <>
      <div className={dialog.field}>
        <label htmlFor="mcp-command" className={dialog.label}>
          Command{' '}
          <span aria-hidden="true" className={dialog.required}>
            *
          </span>
        </label>
        <select
          id="mcp-command"
          value={state.command}
          onChange={(e) => {
            const command = ALLOWED_MCP_COMMANDS.find((c) => c === e.target.value);
            if (command) dispatch({ type: 'set_command', value: command });
          }}
          disabled={submitting}
          className={[dialog.input, styles.select].filter(Boolean).join(' ')}
        >
          {ALLOWED_MCP_COMMANDS.map((command) => (
            <option key={command} value={command}>
              {command}
            </option>
          ))}
        </select>
        <span className={dialog.help}>
          Launcher executable. Only these commands are permitted for security.
        </span>
      </div>

      <div className={dialog.field}>
        <label htmlFor="mcp-args" className={dialog.label}>
          Args{' '}
          <span aria-hidden="true" className={dialog.required}>
            *
          </span>
        </label>
        <input
          id="mcp-args"
          type="text"
          value={state.args}
          onChange={(e) => dispatch({ type: 'set_text', field: 'args', value: e.target.value })}
          placeholder="e.g. -y @modelcontextprotocol/server-github"
          disabled={submitting}
          aria-invalid={!!fieldErrors.args}
          aria-describedby={fieldErrors.args ? 'mcp-args-error' : undefined}
          className={[dialog.input, dialog.mono].filter(Boolean).join(' ')}
          autoComplete="off"
          spellCheck={false}
        />
        {fieldErrors.args && (
          <span id="mcp-args-error" className={dialog.error} role="alert">
            {fieldErrors.args}
          </span>
        )}
        <span className={dialog.help}>Shell metacharacters are not allowed.</span>
      </div>

      <PairEditor
        title="Environment variables (optional)"
        hint="Plain config only. Secret/token/key/auth names are rejected. Use SecretStore for credentials."
        pairs={state.envVars}
        separator="="
        error={fieldErrors.envVars}
        keyText={state.envKey}
        valueText={state.envVal}
        keyPlaceholder="KEY"
        keyLabel="Environment variable key"
        valueLabel="Environment variable value"
        addLabel="Add environment variable"
        removeLabel="Remove env var"
        disabled={submitting}
        onKeyText={(value) => dispatch({ type: 'set_text', field: 'envKey', value })}
        onValueText={(value) => dispatch({ type: 'set_text', field: 'envVal', value })}
        onKeyKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            onAddEnv();
          }
        }}
        onAdd={onAddEnv}
        onRemove={(key) => dispatch({ type: 'remove_env', key })}
      />
    </>
  );
}
