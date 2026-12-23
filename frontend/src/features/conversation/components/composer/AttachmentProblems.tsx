// AttachmentProblems: why Hachi can't read an attached file, and what to do about it.

import { Markdown } from '../../../../components/ui/Markdown';
import type { PendingAttachment } from '../../../../lib/data/types';
import styles from './AttachmentProblems.module.css';

export function AttachmentProblems({ attachments }: { attachments: PendingAttachment[] }) {
  const unreadable = attachments.filter((attachment) => attachment.problem);
  return (
    <div role="status">
      {unreadable.map((attachment) => (
        <div key={attachment.fileId} className={styles.problem}>
          <div className={styles.name}>{attachment.name}</div>
          <Markdown text={attachment.problem ?? ''} />
        </div>
      ))}
    </div>
  );
}
