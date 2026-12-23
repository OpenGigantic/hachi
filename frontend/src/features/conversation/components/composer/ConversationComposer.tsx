// ConversationComposer: the message input row: text/slash-commands,
// attachments, voice modes (push-to-talk/dictate/continuous), and send/stop.
// The slash menu, the voice modes, and the upload live in their hooks
// (useSlashMenu, useComposerVoice, useAttachmentUpload).

import type React from 'react';
import { memo, useEffect, useRef } from 'react';
import { useStore } from '../../../../lib/store/store';
import { Icon } from '../../../../components/icons/Icon';
import { AttachmentChip } from './AttachmentChip';
import { AttachmentProblems } from './AttachmentProblems';
import { PushToTalkRow } from './PushToTalkRow';
import { SlashMenu } from './SlashMenu';
import { useAttachmentUpload } from './useAttachmentUpload';
import { useComposerVoice } from './useComposerVoice';
import { useSlashMenu } from './useSlashMenu';
import { VoiceMenu } from './VoiceMenu';
import { VoiceWave } from './VoiceWave';
import styles from './ConversationComposer.module.css';

interface ConversationComposerProps {
  onOpenSessionsPicker: () => void;
  onStartContinuous: () => void;
  gatewayReady: boolean;
}

export const ConversationComposer = memo(function ConversationComposer({
  onOpenSessionsPicker,
  onStartContinuous,
  gatewayReady,
}: ConversationComposerProps) {
  const composer = useStore((s) => s.composer);
  const slashOpen = useStore((s) => s.slashOpen);
  const streaming = useStore((s) => s.streaming);
  const pendingAttachments = useStore((s) => s.pendingAttachments);
  const setComposer = useStore((s) => s.setComposer);
  const startTask = useStore((s) => s.startTask);
  const stopStreaming = useStore((s) => s.stopStreaming);
  const showToast = useStore((s) => s.showToast);
  const removePendingAttachment = useStore((s) => s.removePendingAttachment);

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const slash = useSlashMenu({ composer, slashOpen, setComposer, onOpenSessionsPicker });
  const voice = useComposerVoice({
    composer,
    setComposer,
    startTask,
    showToast,
    gatewayReady,
    onStartContinuous,
  });
  const { handleFileChange } = useAttachmentUpload();
  const uploading = pendingAttachments.some((attachment) => attachment.uploading);
  const hasUploadError = pendingAttachments.some((attachment) => attachment.error);

  // biome-ignore lint/correctness/useExhaustiveDependencies: the draft text triggers the resize; the effect measures the textarea, not the text
  useEffect(() => {
    const ta = textareaRef.current;
    if (!ta) return;
    ta.style.height = 'auto';
    ta.style.height = `${Math.min(ta.scrollHeight, 140)}px`;
  }, [composer]);

  const canSend =
    (composer.trim().length > 0 || pendingAttachments.length > 0) &&
    !streaming &&
    !uploading &&
    !hasUploadError;

  function handleInput(e: React.ChangeEvent<HTMLTextAreaElement>) {
    setComposer(e.target.value);
  }

  function handleSend() {
    if (canSend) startTask(composer);
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.nativeEvent.isComposing) return;
    if (slash.handleMenuKey(e)) return;
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      if (canSend) startTask(composer);
    }
  }

  return (
    <div className={styles.composerWrap}>
      {/* biome-ignore lint/a11y/useFocusableInteractive: ARIA 1.1 combobox wrapper; focus stays on the textarea inside, which carries aria-autocomplete and aria-activedescendant */}
      <div
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={slash.menuVisible}
        className={styles.composerInner}
      >
        {slash.menuVisible && (
          <SlashMenu
            items={slash.filtered}
            activeIndex={slash.slashIdx}
            onPick={slash.handleSlashPick}
          />
        )}

        {/* Pending attachment chips */}
        {pendingAttachments.length > 0 && (
          <div className={styles.attachmentRow}>
            {pendingAttachments.map((a) => (
              <AttachmentChip
                key={a.fileId}
                attachment={a}
                onRemove={() => {
                  if (a.localUrl) URL.revokeObjectURL(a.localUrl);
                  removePendingAttachment(a.fileId);
                }}
              />
            ))}
          </div>
        )}
        <AttachmentProblems attachments={pendingAttachments} />

        {/* Talk-to-Hachi voice menu */}
        {voice.voiceMenuOpen && <VoiceMenu menuRef={voice.voiceMenuRef} onPick={voice.pickVoice} />}

        {/* Hidden file input (shared by the attach button) */}
        <input
          ref={fileInputRef}
          type="file"
          multiple
          className={styles.fileInput}
          onChange={handleFileChange}
        />

        {/* ── input row: normal + dictate ── */}
        {!voice.isPush && (
          <div className={styles.inputRow}>
            {/* File attach */}
            <button
              type="button"
              className={[
                'hachi-composer-attach-btn',
                styles.attachButton,
                uploading ? styles.attachButtonUploading : '',
                uploading || streaming ? styles.attachButtonBusy : styles.attachButtonReady,
                streaming ? styles.attachButtonDimmed : styles.attachButtonFull,
              ]
                .filter(Boolean)
                .join(' ')}
              onClick={() => fileInputRef.current?.click()}
              disabled={uploading || streaming}
              title="Attach a file"
              aria-label="Attach a file"
            >
              <Icon name={uploading ? 'refresh' : 'paperclip'} size={18} />
            </button>

            <textarea
              ref={textareaRef}
              value={composer}
              onChange={handleInput}
              onKeyDown={handleKeyDown}
              rows={1}
              placeholder="Message Hachi"
              aria-label="Message Hachi"
              aria-autocomplete="list"
              aria-controls={slash.menuVisible ? 'hachi-slash-listbox' : undefined}
              aria-activedescendant={
                slash.menuVisible && slash.slashIdx >= 0
                  ? `slash-item-${slash.slashIdx}`
                  : undefined
              }
              className={styles.textarea}
            />

            {/* Dictating indicator + stop, OR the Talk-to-Hachi mic */}
            {voice.dictating ? (
              <>
                <div className={styles.dictateStatus}>
                  <VoiceWave height={20} color="var(--hachi-brand)" />
                  <span className={styles.dictateLabel}>Dictating…</span>
                </div>
                <button
                  type="button"
                  onClick={voice.stopDictate}
                  title="Stop dictation"
                  aria-label="Stop dictation"
                  className={styles.dictateStopButton}
                >
                  <Icon name="stop" size={15} />
                </button>
              </>
            ) : (
              <button
                ref={voice.voiceBtnRef}
                type="button"
                className={['hachi-composer-voice-btn', styles.voiceButton]
                  .filter(Boolean)
                  .join(' ')}
                onClick={voice.toggleVoiceMenu}
                aria-haspopup="menu"
                aria-expanded={voice.voiceMenuOpen}
                title="Talk to Hachi"
                aria-label="Talk to Hachi"
                style={{
                  background: voice.voiceMenuOpen ? 'var(--hachi-cream)' : undefined,
                  color: voice.voiceMenuOpen ? 'var(--hachi-ink)' : undefined,
                }}
              >
                <Icon name="mic" size={18} />
              </button>
            )}

            {streaming && (
              <button
                type="button"
                className={['hachi-cancel-btn', styles.stopButton].filter(Boolean).join(' ')}
                aria-label="Stop generating"
                onClick={stopStreaming}
                style={{ background: 'transparent' }}
              >
                <Icon name="stop" size={16} />
              </button>
            )}

            <button
              type="button"
              className={['hachi-mcp-submit-btn', styles.submitButton].filter(Boolean).join(' ')}
              aria-label="Send message"
              onClick={handleSend}
              disabled={!canSend}
            >
              <Icon name="send" size={16} />
            </button>
          </div>
        )}

        {/* ── input row: push-to-talk ── */}
        {voice.isPush && (
          <PushToTalkRow
            recording={voice.pushRecording}
            onHoldStart={voice.holdStart}
            onHoldEnd={voice.holdEnd}
            onLeave={voice.exitVoice}
          />
        )}

        {hasUploadError ? (
          <div role="alert" className={`${styles.hint} ${styles.uploadError}`}>
            Remove failed attachments before sending. You can attach them again to retry.
          </div>
        ) : (
          <div className={styles.hint}>
            {canSend && !voice.isPush && !slash.menuVisible
              ? 'Enter to send · Shift+Enter for a new line'
              : 'Type / for commands · You can stop Hachi anytime'}
          </div>
        )}
      </div>
    </div>
  );
});
