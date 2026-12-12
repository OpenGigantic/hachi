// useAttachmentUpload: the composer's file picker. Each picked file shows as a chip at
// once, uploads in the background, and its chip then shows the stored file or the error.

import type React from 'react';
import { useState } from 'react';
import { useStore } from '../../../../lib/store/store';
import {
  uploadFile,
  makeOptimisticAttachment,
  getFileMeta,
} from '../../../../lib/data/domains/files';

export interface AttachmentUpload {
  uploading: boolean;
  handleFileChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
}

export function useAttachmentUpload(): AttachmentUpload {
  const addPendingAttachment = useStore((s) => s.addPendingAttachment);
  const updatePendingAttachment = useStore((s) => s.updatePendingAttachment);
  const [uploading, setUploading] = useState(false);

  function handleFileChange(e: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files ?? []);
    if (!files.length) return;
    // Reset input so picking the same file again re-triggers
    e.target.value = '';

    for (const file of files) {
      // Unique local key so we can update the chip once the server responds.
      const localId = `local-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      // 1. Show the chip immediately with uploading=true.
      const optimistic = makeOptimisticAttachment(file, localId);
      addPendingAttachment(optimistic);
      setUploading(true);

      // 2. Upload in the background; update or error the chip when done.
      // Pass the already-determined mediaType so the server gets it via ?media_type=
      // even when the browser omits the multipart Content-Type (HEIC, AVIF, etc.).
      uploadFile(file, optimistic.mediaType)
        .then(async (realFileId) => {
          const meta = await getFileMeta(realFileId);
          updatePendingAttachment(localId, {
            fileId: realFileId,
            uploading: false,
            name: meta?.name ?? file.name,
            mediaType: meta?.media_type ?? optimistic.mediaType,
            size: meta?.size ?? file.size,
          });
        })
        .catch((err: unknown) => {
          const msg = err instanceof Error ? err.message : 'Upload failed';
          updatePendingAttachment(localId, { uploading: false, error: msg });
        })
        .finally(() => {
          setUploading(false);
        });
    }
  }

  return { uploading, handleFileChange };
}
