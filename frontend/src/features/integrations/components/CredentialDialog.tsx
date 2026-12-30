import { type FormEvent, useState } from 'react';
import { Icon } from '../../../components/icons/Icon';
import { Button } from '../../../components/ui/Button';
import { Modal } from '../../../components/ui/Modal';
import type { CredentialFieldSpec } from '../adapters';
import { submitCredentials } from '../data';
import styles from './CredentialDialog.module.css';
import { CredentialField } from './CredentialField';
import { CredentialTest } from './CredentialTest';
import { DialogHeader } from './DialogHeader';
import dialog from './dialog.module.css';

/** Where existing credentials live, or null when there are none. */
type CredentialSource = 'vault' | 'env' | 'gh' | null;

export type CredentialDialogProps = {
  connectorId: string;
  connectorName: string;
  fields: CredentialFieldSpec[];
  connectorSource?: CredentialSource;
  onClose: () => void;
  onSaved: () => void;
};

type SourceHintProps = {
  source: CredentialSource | undefined;
};

function SourceHint({ source }: SourceHintProps) {
  if (source === 'vault') {
    return (
      <div className={[styles.source, styles.fromVault].filter(Boolean).join(' ')}>
        <Icon name="key" size={13} />
        Credentials already configured. Enter new values to update.
      </div>
    );
  }
  if (source === 'env') {
    return (
      <div className={[styles.source, styles.fromEnv].filter(Boolean).join(' ')}>
        <Icon name="terminal" size={13} />
        Credentials loaded from environment. Set them here to override.
      </div>
    );
  }
  return null;
}

export function CredentialDialog({
  connectorId,
  connectorName,
  fields,
  connectorSource,
  onClose,
  onSaved,
}: CredentialDialogProps) {
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(fields.map((f) => [f.key, ''])),
  );
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});

  function validate(): boolean {
    const errors: Record<string, string> = {};
    for (const field of fields) {
      if (!field.optional && !values[field.key]?.trim()) {
        errors[field.key] = `${field.label} is required.`;
      }
    }
    setFieldErrors(errors);
    return Object.keys(errors).length === 0;
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (submitting) return;
    if (!validate()) return;

    setSubmitting(true);
    setSubmitError(null);

    // Only submit non-empty values.
    const payload: Record<string, string> = {};
    for (const field of fields) {
      const value = values[field.key]?.trim();
      if (value) payload[field.key] = value;
    }

    try {
      await submitCredentials(connectorId, payload);
      onSaved();
    } catch (err: unknown) {
      setSubmitError(err instanceof Error ? err.message : 'Failed to save credentials. Try again.');
      setSubmitting(false);
    }
  }

  function handleClose() {
    if (!submitting) onClose();
  }

  return (
    <Modal
      onClose={handleClose}
      titleId="cred-dialog-title"
      dirtyGuard={submitting || Object.values(values).some((v) => v.length > 0)}
      width={480}
    >
      <DialogHeader
        titleId="cred-dialog-title"
        title={`Configure ${connectorName}`}
        subtitle="Enter your credentials to enable this integration."
        isBusy={submitting}
        onClose={onClose}
      />

      <form onSubmit={handleSubmit} noValidate>
        <div className={dialog.body}>
          <SourceHint source={connectorSource} />

          {fields.map((field) => (
            <CredentialField
              key={field.key}
              field={field}
              value={values[field.key] ?? ''}
              error={fieldErrors[field.key]}
              source={connectorSource ?? null}
              disabled={submitting}
              onChange={(value) => {
                setValues((prev) => ({ ...prev, [field.key]: value }));
                if (fieldErrors[field.key]) {
                  setFieldErrors((prev) => ({ ...prev, [field.key]: '' }));
                }
              }}
            />
          ))}

          <CredentialTest connectorId={connectorId} disabled={submitting} />

          {submitError && (
            <div className={dialog.submitError} role="alert">
              <Icon name="alert" size={14} className={dialog.alignedIcon} />
              {submitError}
            </div>
          )}
        </div>

        <div className={dialog.actions}>
          <Button
            variant="secondary"
            onClick={handleClose}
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
            Save credentials
          </Button>
        </div>
      </form>
    </Modal>
  );
}
