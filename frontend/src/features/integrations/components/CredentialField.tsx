import { useState } from 'react';
import { Icon } from '../../../components/icons/Icon';
import type { CredentialFieldSpec } from '../adapters';
import styles from './CredentialField.module.css';
import dialog from './dialog.module.css';

export type CredentialFieldProps = {
  field: CredentialFieldSpec;
  value: string;
  error: string | undefined;
  source: 'vault' | 'env' | 'gh' | null;
  disabled: boolean;
  onChange: (value: string) => void;
};

export function CredentialField({
  field,
  value,
  error,
  source,
  disabled,
  onChange,
}: CredentialFieldProps) {
  const [showPlain, setShowPlain] = useState(false);
  const hasError = Boolean(error);
  const isSecret = field.secret;
  // A secret that is already saved shows a mask until the user types.
  const placeholder = isSecret && source != null ? '••••••••' : field.placeholder;
  const inputClass = [dialog.input, dialog.mono, styles.input, isSecret && styles.secretInput]
    .filter(Boolean)
    .join(' ');

  return (
    <div className={styles.field}>
      <label htmlFor={`cred-${field.key}`} className={dialog.label}>
        {field.label}
        {!field.optional && (
          <span aria-hidden="true" className={styles.star}>
            *
          </span>
        )}
        {field.optional && <span className={styles.optional}>(optional)</span>}
        {source === 'env' && <span className={styles.envTag}>from environment</span>}
      </label>
      <div className={styles.control}>
        <input
          id={`cred-${field.key}`}
          type={isSecret && !showPlain ? 'password' : 'text'}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          disabled={disabled}
          aria-invalid={hasError}
          aria-describedby={hasError ? `cred-err-${field.key}` : undefined}
          className={inputClass}
          autoComplete={isSecret ? 'off' : 'on'}
          spellCheck={false}
        />
        {isSecret && (
          <button
            type="button"
            onClick={() => setShowPlain(!showPlain)}
            aria-label={showPlain ? 'Hide value' : 'Show value'}
            className={styles.reveal}
          >
            <Icon name={showPlain ? 'eye-off' : 'eye'} size={14} />
          </button>
        )}
      </div>
      {hasError && (
        <span id={`cred-err-${field.key}`} className={styles.error} role="alert">
          {error}
        </span>
      )}
      {field.help_text && <span className={dialog.help}>{field.help_text}</span>}
    </div>
  );
}
