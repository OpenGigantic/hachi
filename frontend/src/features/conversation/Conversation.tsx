// Conversation screen: /conversation
// Faithfully ports prototype markup lines 212–336 and logic handlers.
// Screen-local view state only in useState; all domain mutations go through useStore.
//
// Presentational sub-components (SessionPicker, MessageItem + its ActionCardRow/
// RoutineCard/TtsButton/StreamingText children, the voice/attachment/starter/slash
// rows, ConversationComposer, and ContinuousVoice) live in ./components. This file
// keeps only the screen's own state and layout.

import { useEffect, useRef, useState, useCallback, useMemo } from 'react';
import { useSearch, useNavigate } from '@tanstack/react-router';
import { useStore } from '../../lib/store/store';
import { Icon } from '../../components/icons/Icon';
import { HachiMark } from '../../components/brand/HachiMark';
import { LeashPrompt } from '../../components/brand/LeashPrompt';
import type { Integration } from '../../lib/data/types';
// Side-effect import: registers the "chat" loader with bootstrapLiveData()
// and makes loadSessions available for the per-route refresh below.
import {
  loadSessions,
  loadConversationHistory,
  loadSessionMessages,
  abortSseLive,
  deleteSessionLive,
  cleanupEmptySessionsLive,
} from '../../lib/data/domains/chat';
import ContinuousVoice from './components/ContinuousVoice';
import { getVoiceConfig } from '../../lib/data/domains/voice';
import { SessionPicker } from './components/SessionPicker';
import { MessageItem } from './components/MessageItem';
import { StarterButton } from './components/StarterButton';
import { ConversationComposer } from './components/composer/ConversationComposer';
import { JumpToLatest } from '../../components/ui/JumpToLatest';
import { CHAT_STARTERS } from './starters';
import styles from './Conversation.module.css';

// ---- Conversation component ----------------------------------------

export function Conversation() {
  // Narrow the messages subscription to avoid re-running all derived state on
  // every store flush (which happens ~20×/s during streaming).
  // We subscribe to the array reference directly but use a stable memoized
  // list keyed on a cheap signature so React skips reconciling completed bubbles
  // when only the streaming tail changes.
  const messagesRaw = useStore((s) => s.messages);
  const messagesLen = messagesRaw.length;
  const lastMsgId = messagesLen > 0 ? messagesRaw[messagesLen - 1].id : -1;
  const streaming = useStore((s) => s.streaming);
  const inContext = useStore((s) => s.inContext);
  const operator = useStore((s) => s.operator);
  const sessions = useStore((s) => s.sessions);
  const integrations = useStore((s) => s.integrations);
  const startTask = useStore((s) => s.startTask);
  const icAllow = useStore((s) => s.icAllow);
  const icAlwaysAllow = useStore((s) => s.icAlwaysAllow);
  const icDeny = useStore((s) => s.icDeny);

  const switchSession = useStore((s) => s.switchSession);
  const newSession = useStore((s) => s.newSession);
  const dataMode = useStore((s) => s.dataMode);
  const showToast = useStore((s) => s.showToast);
  // FIX 4: last used model id (from usage SSE event via store)
  const lastUsedModel = useStore((s) => s.lastUsedModel);

  // Optional `?session=<id>` search param, set by memory.tsx when navigating
  // to a past session so we display that session's transcript instead of the active one.
  const { session: sessionParam } = useSearch({ from: '/conversation' });
  const navigate = useNavigate();

  // Memoize the messages array passed to the list: re-create only when length,
  // last id, or streaming flag changes (not on every token flush of the tail).
  // This means the .map() over the list re-runs only on structural changes, not
  // on every ~48ms delta flush. MessageItem is already React.memo'd so even
  // when messages is a new array, unchanged items bail out in reconciliation.
  const streamingText = streaming && messagesLen > 0 ? messagesRaw[messagesLen - 1].text : '';
  // biome-ignore lint/correctness/useExhaustiveDependencies: the list re-creates only when its shape or the streaming tail changes, not on every store flush
  const messages = useMemo(() => messagesRaw, [messagesLen, lastMsgId, streaming, streamingText]);

  const scrollRef = useRef<HTMLDivElement>(null);
  // followOutputRef drives the rAF pin (non-stale); followingState drives the pill render.
  const followOutputRef = useRef(true);
  const [following, setFollowing] = useState(true);
  const scrollRafRef = useRef<number | null>(null);
  // M8: session picker open state
  const [pickerOpen, setPickerOpen] = useState(false);

  // Continuous-voice overlay state
  const [continuousOpen, setContinuousOpen] = useState(false);
  // Track the last completed assistant text so the overlay can auto-TTS it.
  const [lastAssistantText, setLastAssistantText] = useState('');
  // Track whether gateway voice is configured (for graceful fallback).
  const [gatewayVoiceReady, setGatewayVoiceReady] = useState<boolean | null>(null);

  // The transcript is intentionally NOT virtualized. Messages are hard-capped at
  // 400 (store.capMessages), a safe DOM size, and a dynamic virtualizer's
  // ResizeObserver measurement of the actively-streaming (continuously-growing)
  // message caused a main-thread freeze (RESULT_CODE_HUNG). A plain memoized
  // list avoids that: React.memo on MessageItem means only the streaming message
  // re-renders during a turn; all prior messages stay stable. The streaming text
  // itself is chunked (StreamingText) so its own re-render cost is bounded.
  const lastMsg = messages.length > 0 ? messages[messages.length - 1] : null;
  const isStreamingLast = streaming && lastMsg?.role === 'hachi';

  // Streaming chat was silent to screen readers: no aria-live region existed
  // at all. Announce the reply once it finishes streaming (not on every token flush,
  // which would be both spammy and defeat the point of chunking the visible render).
  const [srAnnouncement, setSrAnnouncement] = useState('');
  // biome-ignore lint/correctness/useExhaustiveDependencies: announces once streaming stops or the last reply's text changes; srAnnouncement is only compared
  useEffect(() => {
    if (streaming) return;
    if (
      lastMsg &&
      lastMsg.role === 'hachi' &&
      lastMsg.text.trim() &&
      lastMsg.text !== srAnnouncement
    ) {
      setSrAnnouncement(lastMsg.text);
    }
  }, [streaming, lastMsg?.text]);

  // Refresh recent sessions list on navigate-to (idempotent loader)
  useEffect(() => {
    void loadSessions();
  }, []);

  // Probe gateway voice config once on mount to decide default mode.
  useEffect(() => {
    getVoiceConfig()
      .then((cfg) => setGatewayVoiceReady(cfg.configured))
      .catch(() => setGatewayVoiceReady(false));
  }, []);

  // While the continuous overlay is open, track the last completed (non-streaming)
  // assistant message so the overlay can auto-speak it via gateway/browser TTS.
  // biome-ignore lint/correctness/useExhaustiveDependencies: re-checks when a turn finishes or a message arrives, not on every token flush
  useEffect(() => {
    if (!continuousOpen) return;
    if (streaming) return; // still in-flight; wait for it to finish
    const last = [...messages].reverse().find((m) => m.role === 'hachi' && m.text.trim());
    if (last && last.text !== lastAssistantText) {
      setLastAssistantText(last.text);
    }
  }, [streaming, messages.length, continuousOpen]);

  // Restore conversation history on mount and when the active session changes.
  // Guards: skipped in mock mode, skipped if a stream is in-flight.
  // Skipped when a past-session param is present (handled by the effect below).
  const activeSessionId = sessions.find((s) => s.active)?.id ?? null;
  useEffect(() => {
    if (sessionParam && sessionParam !== activeSessionId) {
      // Past-session display handled by the sessionParam effect below.
      return;
    }
    void loadConversationHistory();
    // Re-run whenever the active session id changes (e.g. user switches sessions
    // or the sessions list loads for the first time on a refresh).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSessionId, sessionParam]);

  // When a past session id arrives via ?session=<id>, fetch and display its transcript.
  // This is display-only: sending a message still goes to the active/new session.
  // biome-ignore lint/correctness/useExhaustiveDependencies: only a new session param loads a transcript, not a change of the active session
  useEffect(() => {
    if (!sessionParam) return;
    if (sessionParam === activeSessionId) {
      // Same as the live session, so show the normal conversation history.
      void loadConversationHistory();
      return;
    }
    // Load the selected past session's transcript.
    void loadSessionMessages(sessionParam)
      .then((msgs) => {
        if (msgs === null) {
          // 404 or unavailable: fall back to the active session
          showToast('Session not found. Showing the current conversation', 'info');
          void loadConversationHistory();
        } else if (msgs.length === 0) {
          useStore.getState().hydrate({ messages: [] });
        } else {
          useStore.getState().hydrate({ messages: msgs });
        }
      })
      .catch(() => {
        showToast('Could not load session history', 'blocked');
        void loadConversationHistory();
      });
    // Only re-run when the session param changes (ignore activeSessionId here).
  }, [sessionParam]);

  // Abort the SSE stream when the conversation screen unmounts so the reader
  // is released and the idle timeout doesn't keep it alive in the background.
  useEffect(() => {
    return () => {
      abortSseLive();
    };
  }, []);

  // Follow output while the user is near the bottom.
  // Use requestAnimationFrame to batch many rapid flush events into at most one
  // scrollTop write per frame (~60/s cap), avoiding a forced layout reflow on
  // every ~48ms token flush (~20/s). The rAF is cancelled and re-scheduled on
  // each effect run so multiple flushes in the same frame coalesce into one write.
  const streamingLen = isStreamingLast ? (lastMsg?.text.length ?? 0) : 0;
  // biome-ignore lint/correctness/useExhaustiveDependencies: new messages and streamed text trigger the pin; the effect reads the DOM, not them
  useEffect(() => {
    if (!followOutputRef.current || !scrollRef.current) return;
    const el = scrollRef.current;
    // Cancel any pending rAF from a prior flush in this same frame
    if (scrollRafRef.current != null) {
      cancelAnimationFrame(scrollRafRef.current);
    }
    scrollRafRef.current = requestAnimationFrame(() => {
      scrollRafRef.current = null;
      if (followOutputRef.current && el) {
        el.scrollTop = el.scrollHeight;
      }
    });
  }, [messages.length, streamingLen]);

  const handleTranscriptScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 96;
    followOutputRef.current = atBottom;
    setFollowing(atBottom);
  }, []);

  const jumpToLatest = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
    followOutputRef.current = true;
    setFollowing(true);
    el.focus();
  }, []);

  const chatEmpty = messages.length === 0;

  // Computed state text for header (prototype logic line 2187).
  // Derive `working` from `streaming` alone. The old empty-bubble
  // clause ( m.text === '' ) pinned "Hachi is working" forever when a POST
  // failed and left an empty, non-streaming assistant bubble.
  const working = streaming;
  const chatState = working ? 'Hachi is working' : 'Hachi is on watch';

  // Active session title: only use a session explicitly marked active.
  // Falling back to sessions[0] would show the previous session's title on a fresh
  // conversation (newSessionLive clears all active flags but keeps the list).
  const activeSession = sessions.find((s) => s.active) ?? null;
  const sessionLabel = activeSession?.title ?? 'New conversation';

  // True when we're displaying a historical session that is not the live one.
  const isPastSession = !!(sessionParam && sessionParam !== activeSessionId);

  // Filter chat starters to those whose integration is connected (or have no requirement)
  const connectedIntegrationNames = new Set(
    (integrations as Integration[]).filter((i) => i.status === 'connected').map((i) => i.name),
  );
  const visibleStarters = CHAT_STARTERS.filter(
    (s) => !s.requiresIntegration || connectedIntegrationNames.has(s.requiresIntegration),
  );

  const handleDeleteSession = (sessionId: string) => {
    if (dataMode !== 'live') {
      showToast('Session deletion is available in live mode only', 'blocked');
      return;
    }
    void (async () => {
      const ok = await deleteSessionLive(sessionId);
      if (ok) {
        showToast('Session deleted', 'success');
      } else {
        showToast('Could not delete session. Please try again', 'blocked');
      }
    })();
  };

  // FIX 3: clean up 0-message sessions via backend route
  const handleCleanupEmpty = () => {
    if (dataMode !== 'live') {
      showToast('Available in live mode only', 'blocked');
      return;
    }
    void (async () => {
      await cleanupEmptySessionsLive();
      showToast('Empty sessions cleaned up', 'success');
    })();
  };

  // Retry in place: reuses the failed assistant bubble and
  // re-sends the last prompt without appending a duplicate "you" message. Also relies
  // on the SSE session guard (chat.ts) so a stale stream can't render a foreign reply.
  const handleRetry = useCallback(() => {
    useStore.getState().retryLastMessage();
  }, []);

  return (
    <div className={styles.root}>
      {/* ---- header ---- */}
      <div className={styles.header}>
        {/* Session title: click to open the session picker */}
        <div className={styles.titleWrap}>
          <button
            type="button"
            className={['hachi-session-title-btn', styles.sessionTitleButton]
              .filter(Boolean)
              .join(' ')}
            aria-haspopup="menu"
            aria-expanded={pickerOpen}
            onClick={() => setPickerOpen((v) => !v)}
            // Names the action as well as the session; the bare label told users nothing
            // about the picker. Keeps the full title, which the 320px maxWidth truncates.
            title={`${sessionLabel}: switch conversation`}
            style={{ borderRadius: 8 }}
          >
            <span className={styles.sessionTitle}>{sessionLabel}</span>
            <span
              className={[styles.chevron, pickerOpen ? styles.chevronOpen : styles.chevronClosed]
                .filter(Boolean)
                .join(' ')}
            >
              <Icon name="chevron-down" size={12} />
            </span>
          </button>
          {pickerOpen && (
            <SessionPicker
              sessions={sessions}
              activeId={activeSession?.id ?? null}
              onSwitch={(id) => switchSession(id)}
              onNew={() => newSession()}
              onDelete={handleDeleteSession}
              onCleanupEmpty={handleCleanupEmpty}
              onClose={() => setPickerOpen(false)}
            />
          )}
        </div>
        <span data-status className={styles.statusText}>
          {chatState}
        </span>
      </div>

      {/* Announces the completed reply to screen readers. Streaming updates the
          visible transcript on every chunk, but this only updates once per turn. */}
      <div className="hachi-sr-only" aria-live="polite" role="status">
        {srAnnouncement}
      </div>

      {/* Past-session read-only banner */}
      {isPastSession && (
        <div role="status" className={styles.pastBanner}>
          <Icon name="lock" size={13} />
          Viewing a past conversation (read-only)
          <button
            type="button"
            className={['hachi-ghost-icon-btn-bg', styles.pastBannerButton]
              .filter(Boolean)
              .join(' ')}
            onClick={() => navigate({ to: '/conversation' })}
          >
            Back to current conversation
          </button>
        </div>
      )}

      {/* ---- transcript scroll area ---- */}
      <div className={styles.transcript}>
        {!following && (streaming || messages.length > 0) && (
          <JumpToLatest onClick={jumpToLatest} label="↓ New reply" />
        )}
        <div
          ref={scrollRef}
          onScroll={handleTranscriptScroll}
          className={['hachi-scroll', styles.scrollArea].filter(Boolean).join(' ')}
        >
          <div className={styles.transcriptColumn}>
            {/* ---- empty / welcome state ---- */}
            {chatEmpty && (
              <div className={styles.welcome}>
                <HachiMark size={56} />
                <div>
                  <div className={styles.welcomeTitle}>Hachi is on watch</div>
                  <div className={styles.welcomeSubtitle}>
                    What would you like to do? Hachi works on your machine and asks before anything
                    risky.
                  </div>
                </div>
                {/* Only show starters whose integration is connected */}
                {visibleStarters.length > 0 && (
                  <div className={styles.starterRow}>
                    {visibleStarters.map((s) => (
                      <StarterButton
                        key={s.label}
                        label={s.label}
                        icon={s.icon}
                        onClick={() => startTask(s.text)}
                      />
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* ---- message list (plain, memoized; capped at 400 messages) ---- */}
            {!chatEmpty && (
              <div className={styles.messageList}>
                {messages.map((msg, idx) => {
                  const isLast = idx === messages.length - 1;
                  const streamingThis = isLast && isStreamingLast;
                  return (
                    // `contain: content` on the streaming row bounds its reflow/paint
                    // so the growing text never re-lays-out the messages above it.
                    <div key={msg.id} className={streamingThis ? styles.streamingRow : undefined}>
                      <MessageItem
                        msg={msg}
                        isLast={isLast}
                        isStreaming={streamingThis}
                        operator={operator}
                        onRetry={handleRetry}
                        lastUsedModel={isLast ? lastUsedModel : null}
                      />
                    </div>
                  );
                })}
              </div>
            )}

            {/* ---- in-context leash prompt ---- */}
            {inContext && (
              <div className={styles.leashRow}>
                {/* spacer aligns with Hachi avatar column */}
                <div className={styles.avatarSpacer} />
                <LeashPrompt
                  request={inContext.request}
                  action={inContext.action}
                  why={inContext.why}
                  onAllowOnce={icAllow}
                  onAlwaysAllow={icAlwaysAllow}
                  onDecline={icDeny}
                />
              </div>
            )}
          </div>
        </div>
      </div>
      {/* end transcript scroll wrapper */}

      {/* ---- composer (hidden while viewing a past session) ---- */}
      {!isPastSession && (
        <ConversationComposer
          onOpenSessionsPicker={() => setPickerOpen(true)}
          onStartContinuous={() => setContinuousOpen(true)}
          gatewayReady={gatewayVoiceReady ?? false}
        />
      )}

      {/* ---- continuous voice overlay ---- */}
      <ContinuousVoice
        open={continuousOpen}
        gatewayReady={gatewayVoiceReady ?? false}
        streaming={streaming}
        assistantText={lastAssistantText}
        onTranscript={(text) => {
          // Reuse the same send path as the composer.
          useStore.getState().startTask(text);
        }}
        onClose={() => {
          setContinuousOpen(false);
          setLastAssistantText('');
        }}
      />
    </div>
  );
}
