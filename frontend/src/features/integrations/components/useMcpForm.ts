import { type FormEvent, useReducer } from 'react';
import { useStore } from '../../../lib/store/store';
import type { AddMcpServerInput, McpCommand, McpTransport } from '../mcpData';
import { addMcpServer, validateMcpServerInput } from '../mcpData';

type ErrorField = 'name' | 'args' | 'envVars' | 'url';
type TextField = 'args' | 'envKey' | 'envVal' | 'headerKey' | 'headerVal' | 'name' | 'url';

export type McpFormState = {
  name: string;
  transport: McpTransport;
  // stdio fields
  command: McpCommand;
  args: string;
  envKey: string;
  envVal: string;
  envVars: Record<string, string>;
  // sse/http fields
  url: string;
  headerKey: string;
  headerVal: string;
  headers: Record<string, string>;
  // submit state
  submitting: boolean;
  submitError: string | null;
  fieldErrors: Partial<Record<ErrorField, string>>;
};

export type McpFormAction =
  | { type: 'set_text'; field: TextField; value: string }
  | { type: 'set_transport'; value: McpTransport }
  | { type: 'set_command'; value: McpCommand }
  | { type: 'add_env' }
  | { type: 'remove_env'; key: string }
  | { type: 'add_header' }
  | { type: 'remove_header'; key: string }
  | { type: 'set_submitting'; value: boolean }
  | { type: 'set_submit_error'; value: string | null }
  | { type: 'set_field_error'; field: ErrorField; value: string };

function without(pairs: Record<string, string>, key: string): Record<string, string> {
  const next = { ...pairs };
  delete next[key];
  return next;
}

function formReducer(state: McpFormState, action: McpFormAction): McpFormState {
  switch (action.type) {
    case 'set_text':
      // Editing a field clears its error.
      return {
        ...state,
        [action.field]: action.value,
        fieldErrors: { ...state.fieldErrors, [action.field]: undefined },
      };
    case 'set_transport':
      return { ...state, transport: action.value, fieldErrors: {} };
    case 'set_command':
      return { ...state, command: action.value };
    case 'add_env': {
      if (!state.envKey.trim()) return state;
      return {
        ...state,
        envVars: { ...state.envVars, [state.envKey.trim()]: state.envVal },
        envKey: '',
        envVal: '',
        fieldErrors: { ...state.fieldErrors, envVars: undefined },
      };
    }
    case 'remove_env':
      return { ...state, envVars: without(state.envVars, action.key) };
    case 'add_header': {
      if (!state.headerKey.trim()) return state;
      return {
        ...state,
        headers: { ...state.headers, [state.headerKey.trim()]: state.headerVal },
        headerKey: '',
        headerVal: '',
      };
    }
    case 'remove_header':
      return { ...state, headers: without(state.headers, action.key) };
    case 'set_submitting':
      return { ...state, submitting: action.value };
    case 'set_submit_error':
      return { ...state, submitError: action.value };
    case 'set_field_error':
      return { ...state, fieldErrors: { ...state.fieldErrors, [action.field]: action.value } };
  }
}

const initialFormState: McpFormState = {
  name: '',
  transport: 'stdio',
  command: 'npx',
  args: '',
  envKey: '',
  envVal: '',
  envVars: {},
  url: '',
  headerKey: '',
  headerVal: '',
  headers: {},
  submitting: false,
  submitError: null,
  fieldErrors: {},
};

const ERROR_FIELDS: readonly string[] = ['name', 'args', 'envVars', 'url'];

function isErrorField(field: string): field is ErrorField {
  return ERROR_FIELDS.includes(field);
}

/** State and submission of the "Add MCP server" form. */
export function useMcpForm(onClose: () => void) {
  const [state, dispatch] = useReducer(formReducer, initialFormState);

  /** Adds the typed environment variable to the list. */
  function addEnv() {
    const result = validateMcpServerInput({
      name: state.name,
      transport: state.transport,
      command: state.command,
      args: state.args,
      envVars: { ...state.envVars, [state.envKey]: state.envVal },
    });
    if (!result.ok && result.field === 'envVars') {
      dispatch({ type: 'set_field_error', field: 'envVars', value: result.message });
    } else {
      dispatch({ type: 'add_env' });
    }
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (state.submitting) return;

    const input: AddMcpServerInput = {
      name: state.name.trim(),
      transport: state.transport,
      // stdio
      command: state.command,
      args: state.args.trim(),
      envVars: state.envVars,
      // sse/http
      url: state.url.trim(),
      headers: state.headers,
    };

    const result = validateMcpServerInput(input);
    if (!result.ok) {
      if (isErrorField(result.field)) {
        dispatch({ type: 'set_field_error', field: result.field, value: result.message });
      } else {
        dispatch({ type: 'set_submit_error', value: result.message });
      }
      return;
    }

    dispatch({ type: 'set_submitting', value: true });
    dispatch({ type: 'set_submit_error', value: null });

    try {
      await addMcpServer(input);
      useStore.getState().showToast(`MCP server "${input.name}" registered`, 'success');
      onClose();
    } catch (err: unknown) {
      const message =
        err instanceof Error
          ? err.message
          : 'Failed to register MCP server. Check the server name and args, then try again.';
      dispatch({ type: 'set_submit_error', value: message });
      dispatch({ type: 'set_submitting', value: false });
    }
  }

  return { state, dispatch, addEnv, handleSubmit };
}
