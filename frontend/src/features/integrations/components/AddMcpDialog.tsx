import { Icon } from '../../../components/icons/Icon';
import { Button } from '../../../components/ui/Button';
import { Modal } from '../../../components/ui/Modal';
import type { McpTransport } from '../mcpData';
import { isMcpFormDirty } from '../mcpForm';
import styles from './AddMcpDialog.module.css';
import { DialogHeader } from './DialogHeader';
import dialog from './dialog.module.css';
import { McpRemoteFields } from './McpRemoteFields';
import { McpStdioFields } from './McpStdioFields';
import { useMcpForm } from './useMcpForm';

const TRANSPORT_HINTS: Record<McpTransport, string> = {
  stdio: 'stdio: launches a local process via command + args.',
  sse: 'SSE: connects to a server-sent events endpoint.',
  http: 'HTTP: connects to a streamable HTTP endpoint.',
};

const TRANSPORTS: McpTransport[] = ['stdio', 'sse', 'http'];

export type AddMcpDialogProps = {
  onClose: () => void;
};

export function AddMcpDialog({ onClose }: AddMcpDialogProps) {
  const { state, dispatch, addEnv, handleSubmit } = useMcpForm(onClose);
  const { submitting, fieldErrors } = state;

  return (
    <Modal
      onClose={() => {
        if (!submitting) onClose();
      }}
      titleId="add-mcp-dialog-title"
      dirtyGuard={submitting || isMcpFormDirty(state)}
      width={520}
    >
      <DialogHeader
        titleId="add-mcp-dialog-title"
        title="Add MCP server"
        subtitle="Register a new Model Context Protocol server for Hachi to call."
        isBusy={submitting}
        onClose={onClose}
      />

      <form onSubmit={handleSubmit} noValidate>
        <div className={dialog.body}>
          <div className={dialog.field}>
            <label htmlFor="mcp-name" className={dialog.label}>
              Server name{' '}
              <span aria-hidden="true" className={dialog.required}>
                *
              </span>
            </label>
            <input
              id="mcp-name"
              type="text"
              value={state.name}
              onChange={(e) => dispatch({ type: 'set_text', field: 'name', value: e.target.value })}
              placeholder="e.g. github"
              disabled={submitting}
              aria-invalid={!!fieldErrors.name}
              aria-describedby={fieldErrors.name ? 'mcp-name-error' : undefined}
              className={dialog.input}
              autoComplete="off"
              spellCheck={false}
            />
            {fieldErrors.name && (
              <span id="mcp-name-error" className={dialog.error} role="alert">
                {fieldErrors.name}
              </span>
            )}
            <span className={dialog.help}>Letters, digits, hyphens, underscores only.</span>
          </div>

          <div className={dialog.field}>
            <span className={dialog.label}>
              Transport{' '}
              <span aria-hidden="true" className={dialog.required}>
                *
              </span>
            </span>
            <div className={styles.transports}>
              {TRANSPORTS.map((transport) => (
                <button
                  key={transport}
                  type="button"
                  aria-pressed={state.transport === transport}
                  onClick={() => dispatch({ type: 'set_transport', value: transport })}
                  disabled={submitting}
                  className={styles.transport}
                >
                  {transport}
                </button>
              ))}
            </div>
            <span className={dialog.help}>{TRANSPORT_HINTS[state.transport]}</span>
          </div>

          {state.transport === 'stdio' ? (
            <McpStdioFields state={state} dispatch={dispatch} onAddEnv={addEnv} />
          ) : (
            <McpRemoteFields state={state} dispatch={dispatch} />
          )}

          {state.submitError && (
            <div className={dialog.submitError} role="alert">
              <Icon name="alert" size={14} className={dialog.alignedIcon} />
              {state.submitError}
            </div>
          )}
        </div>

        <div className={dialog.actions}>
          <Button
            variant="secondary"
            onClick={onClose}
            disabled={submitting}
            style={{ flex: 1, height: 42 }}
          >
            Cancel
          </Button>
          <Button
            variant="primary"
            type="submit"
            loading={submitting}
            style={{ flex: 1, height: 42 }}
          >
            Register server
          </Button>
        </div>
      </form>
    </Modal>
  );
}
