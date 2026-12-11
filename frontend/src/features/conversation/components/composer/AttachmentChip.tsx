// AttachmentChip: a pending/uploaded attachment pill in the composer.

import { Icon } from '../../../../components/icons/Icon';
import type { PendingAttachment } from '../../../../lib/data/types';
import { openFileContent } from '../../../../lib/data/domains/files';
import { attMeta, sizeStr } from '../../attachments';
import styles from './AttachmentChip.module.css';

interface AttachmentChipProps {
  attachment: PendingAttachment;
  onRemove: () => void;
}

export function AttachmentChip({ attachment, onRemove }: AttachmentChipProps) {
  const meta = attMeta(attachment.name, attachment.mediaType);
  const hasError = !!attachment.error;
  const canOpen = !attachment.uploading && !hasError && !attachment.fileId.startsWith('local-');

  // Second line: error → upload status → "Type · size".
  const sub = hasError
    ? attachment.error && attachment.error.length <= 32
      ? attachment.error
      : 'Upload failed. Hover for details'
    : attachment.uploading
      ? 'Uploading…'
      : meta.label + (attachment.size ? ` · ${sizeStr(attachment.size)}` : '');

  return (
    <div
      title={attachment.error ?? attachment.name}
      className={[
        styles.chip,
        hasError ? styles.chipError : styles.chipOk,
        attachment.uploading ? styles.chipUploading : styles.chipSettled,
      ]
        .filter(Boolean)
        .join(' ')}
      style={{
        border: `0.5px solid ${hasError ? 'var(--hachi-danger)' : 'var(--hachi-line)'}`,
        borderRadius: 11,
      }}
    >
      {/* Thumbnail (image) or icon tile */}
      {meta.isImage && attachment.localUrl ? (
        <div
          className={styles.thumbnail}
          style={{
            backgroundImage: `url("${attachment.localUrl}")`,
            backgroundSize: 'cover',
            backgroundPosition: 'center',
          }}
        />
      ) : (
        <div
          className={styles.fileIcon}
          style={{ color: hasError ? 'var(--hachi-danger)' : meta.tint }}
        >
          <Icon name={hasError ? 'circle-alert' : meta.icon} size={17} />
        </div>
      )}

      {/* Name + meta: clicking opens the uploaded file */}
      <button
        type="button"
        onClick={() => {
          if (canOpen) void openFileContent(attachment.fileId);
        }}
        disabled={!canOpen}
        className={[styles.body, canOpen ? styles.bodyOpenable : styles.bodyStatic]
          .filter(Boolean)
          .join(' ')}
      >
        <span
          className={[styles.name, hasError ? styles.nameError : styles.nameOk]
            .filter(Boolean)
            .join(' ')}
        >
          {attachment.name}
        </span>
        <span
          className={[styles.detail, hasError ? styles.detailError : styles.detailOk]
            .filter(Boolean)
            .join(' ')}
        >
          {sub}
        </span>
      </button>

      {/* Remove button */}
      <button
        type="button"
        className={['hachi-attachment-remove-btn', styles.removeButton].filter(Boolean).join(' ')}
        onClick={onRemove}
        title="Remove"
        aria-label={`Remove ${attachment.name}`}
        style={{ background: 'transparent', color: 'var(--hachi-muted)' }}
      >
        <Icon name="x" size={13} />
      </button>
    </div>
  );
}
