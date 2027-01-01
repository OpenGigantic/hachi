// Conversation screen, shown on Home: /
// Faithfully ports prototype markup lines 212–336 and logic handlers.
// Screen-local view state only in useState; all domain mutations go through useStore.
//
// Presentational sub-components (SessionPicker, MessageItem + its ActionCardRow/
// RoutineCard/TtsButton/StreamingText children, the voice/attachment/starter/slash
// rows, ConversationComposer, and ContinuousVoice) live in ./components. This file
// keeps only the screen's own state and layout.

import { useNavigate, useSearch } from '@tanstack/react-router';
import { type ReactNode, useCallback, useEffect, useRef, useState } from 'react';
import { HachiMascot } from '../../components/brand/HachiMascot';
import { LeashPrompt } from '../../components/brand/LeashPrompt';
import { Icon } from '../../components/icons/Icon';
import { TopBarActions } from '../../components/shell/TopBarActions';
import { JumpToLatest } from '../../components/ui/JumpToLatest';
import { PendingCard } from '../../components/ui/PendingCard';
import { RoundIconButton } from '../../components/ui/RoundIconButton';
// Side-effect import: registers the "chat" loader with bootstrapLiveData()
// and makes loadSessions available for the per-route refresh below.
import {
  cleanupEmptySessionsLive,
  getLiveSessionId,
  leaveConversationPageLive,
  loadConversationHistory,
  loadSessions,
} from '../../lib/data/domains/chat';
import { canResend, isUnfinished, isWorking } from '../../lib/data/domains/chatTranscript';
import { getVoiceConfig } from '../../lib/data/domains/voice';
import type { Integration, Session } from '../../lib/data/types';
import { useHachiStatus } from '../../lib/hooks/useHachiStatus';
import { useIsMobile } from '../../lib/hooks/useMediaQuery';
import { useTaskStartBlocker } from '../../lib/hooks/useTaskStarter';
import { useStore } from '../../lib/store/store';
import styles from './Conversation.module.css';
import ContinuousVoice from './components/ContinuousVoice';
import { ConversationComposer } from './components/composer/ConversationComposer';
import { DeleteConversationDialog } from './components/DeleteConversationDialog';
import { MessageItem } from './components/MessageItem';
import { SessionPicker } from './components/SessionPicker';
import { StarterButton } from './components/StarterButton';
import {
  editMessage,
  loadSessionTurnRatings,
  openPastConversation,
  rateTurnInteraction,
  type TurnInteraction,
  type TurnRating,
} from './data';
import { canEditMessage } from './editing';
import { CHAT_STARTERS, FIRST_VISIT_STARTERS } from './starters';
import { useChatMark } from './useChatMark';
import { useFollowOutput } from './useFollowOutput';

// ---- Conversation component ----------------------------------------

interface ConversationProps {
  /** Controls placed after New chat, such as the activity toggle: in the header, or in
   * the top bar on a phone. */
  headerActions?: ReactNode;
  /** A card that floats over the transcript's right side, such as the activity panel. */
  aside?: ReactNode;
  /** Whether the card is in place; while false it slides in or out, hidden from
   * assistive tech. Defaults to whether there is a card. */
  isAsideShown?: boolean;
}

export function Conversation({
  headerActions,
  aside,
  isAsideShown = Boolean(aside),
}: ConversationProps) {
  // Memory links to a read-only transcript with ?session=<id>.
  const { session: sessionParam } = useSearch({ from: '/' });
  const navigate = useNavigate();
  const sessions = useStore((s) => s.sessions);
  const activeSession = sessions.find((s) => s.active);
  const activeSessionId = activeSession?.id;
  const pastId = sessionParam && sessionParam !== activeSessionId ? sessionParam : undefined;
  const isPastSession = !!pastId;
  const pastMessages = useStore((s) =>
    s.pastConversation?.sessionId === pastId ? s.pastConversation?.messages : undefined,
  );
  const loadingHistory = isPastSession && !pastMessages;

  const liveMessages = useStore((s) => s.messages);
  const streaming = useStore((s) => !isPastSession && s.streaming);
  const inContext = useStore((s) => (isPastSession ? null : s.inContext));
  const operator = useStore((s) => s.operator);
  const integrations = useStore((s) => s.integrations);
  const startTask = useStore((s) => s.startTask);
  const retryMessage = useStore((s) => s.retryMessage);
  const openSetup = useStore((s) => s.openSetup);
  const sessionsLoaded = useStore((s) => s.loaded.sessions);
  const isMobile = useIsMobile();
  const icAllow = useStore((s) => s.icAllow);
  const icAlwaysAllow = useStore((s) => s.icAlwaysAllow);
  const icDeny = useStore((s) => s.icDeny);

  const switchSession = useStore((s) => s.switchSession);
  const newSession = useStore((s) => s.newSession);
  const dataMode = useStore((s) => s.dataMode);
  const showToast = useStore((s) => s.showToast);

  const messages = isPastSession ? (pastMessages ?? []) : liveMessages;
  const chatEmpty = messages.length === 0;

  useChatMark();
  const { scrollRef, contentRef, isAway, onScroll, jumpToEnd } = useFollowOutput(chatEmpty);
  // M8: session picker open state
  const [pickerOpen, setPickerOpen] = useState(false);
  const pickerButton = useRef<HTMLButtonElement>(null);
  const [deleting, setDeleting] = useState<Session | null>(null);

  // Continuous-voice overlay state
  const [continuousOpen, setContinuousOpen] = useState(false);
  // Track the last completed assistant text so the overlay can auto-TTS it.
  const [lastAssistantText, setLastAssistantText] = useState('');
  // Track whether gateway voice is configured (for graceful fallback).
  const [gatewayVoiceReady, setGatewayVoiceReady] = useState<boolean | null>(null);
  // Saved thumbs-up / thumbs-down ratings for the current conversation, keyed by turn id.
  const [turnRatings, setTurnRatings] = useState<Record<string, TurnInteraction>>({});
  const [pendingRatings, setPendingRatings] = useState<ReadonlySet<string>>(() => new Set());
  const turnRatingsRef = useRef(turnRatings);
  turnRatingsRef.current = turnRatings;
  const ratingSessionId = pastId ?? activeSessionId ?? null;

  // The transcript is intentionally NOT virtualized. Messages are hard-capped at
  // 400 (store.capMessages), a safe DOM size, and a dynamic virtualizer's
  // ResizeObserver measurement of the actively-streaming (continuously-growing)
  // message caused a main-thread freeze (RESULT_CODE_HUNG). A plain memoized
  // list avoids that: React.memo on MessageItem means only the streaming message
  // re-renders during a turn; all prior messages stay stable. The streaming text
  // itself is chunked (StreamingText) so its own re-render cost is bounded.
  const lastMsg = messages.length > 0 ? messages[messages.length - 1] : null;
  const editView = {
    liveSessionId: getLiveSessionId(),
    // A stopped turn can still say something, which would then stand below the edit.
    streaming: streaming || liveMessages.some(isUnfinished),
    isPastSession,
  };
  const isStreamingLast = streaming && lastMsg?.role === 'hachi';

  // Streaming chat was silent to screen readers: no aria-live region existed
  // at all. Announce the reply once it finishes streaming (not on every token flush,
  // which would be both spammy and defeat the point of chunking the visible render).
  const [srAnnouncement, setSrAnnouncement] = useState('');
  // biome-ignore lint/correctness/useExhaustiveDependencies: announces once streaming stops or the last reply's text changes; srAnnouncement is only compared
  useEffect(() => {
    if (isPastSession) {
      setSrAnnouncement('');
      return;
    }
    if (streaming) return;
    if (
      lastMsg &&
      lastMsg.role === 'hachi' &&
      lastMsg.text.trim() &&
      lastMsg.text !== srAnnouncement
    ) {
      setSrAnnouncement(lastMsg.text);
    }
  }, [isPastSession, streaming, lastMsg?.text]);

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
  // biome-ignore lint/correctness/useExhaustiveDependencies: a change to the active session reloads its history
  useEffect(() => {
    if (!isPastSession) void loadConversationHistory();
  }, [activeSessionId, isPastSession]);

  useEffect(() => {
    if (!pastId) return;
    return openPastConversation(pastId, () => {
      void navigate({ to: '/', replace: true });
    });
  }, [pastId, navigate]);

  useEffect(() => leaveConversationPageLive, []);

  // Load saved ratings for the displayed conversation once streaming settles.
  // biome-ignore lint/correctness/useExhaustiveDependencies: reloads when the session changes or a turn finishes
  useEffect(() => {
    if (!ratingSessionId) {
      setTurnRatings({});
      return;
    }
    if (streaming) return;
    let cancelled = false;
    void loadSessionTurnRatings(ratingSessionId).then((loaded) => {
      if (!cancelled) setTurnRatings(loaded);
    });
    return () => {
      cancelled = true;
    };
  }, [ratingSessionId, streaming, messages.length]);

  const handleRateTurn = useCallback((turnId: string, rating: TurnRating) => {
    const entry = turnRatingsRef.current[turnId];
    if (!entry || entry.rating === rating) return;
    setPendingRatings((prev) => {
      if (prev.has(turnId)) return prev;
      const next = new Set(prev);
      next.add(turnId);
      return next;
    });
    void rateTurnInteraction(entry.id, rating).then((ok) => {
      if (ok) {
        setTurnRatings((prev) => {
          const current = prev[turnId];
          if (!current) return prev;
          return { ...prev, [turnId]: { ...current, rating } };
        });
      }
      setPendingRatings((prev) => {
        if (!prev.has(turnId)) return prev;
        const next = new Set(prev);
        next.delete(turnId);
        return next;
      });
    });
  }, []);

  // An empty assistant bubble after a failed send does not mean Hachi is working.
  const { state } = useHachiStatus();
  const startBlocked = useTaskStartBlocker();

  // Active session title: only use a session explicitly marked active.
  // Falling back to sessions[0] would show the previous session's title on a fresh
  // conversation (newSessionLive clears all active flags but keeps the list).
  const sessionLabel = isPastSession
    ? (sessions.find((s) => s.id === pastId)?.title ?? 'Past conversation')
    : (activeSession?.title ?? 'New chat');

  function selectConversation(id: string) {
    switchSession(id);
    if (sessionParam) void navigate({ to: '/' });
    pickerButton.current?.focus();
  }

  function startConversation() {
    newSession();
    if (sessionParam) void navigate({ to: '/' });
  }

  // Filter chat starters to those whose integration is connected (or have no requirement)
  const connectedIntegrationNames = new Set(
    (integrations as Integration[]).filter((i) => i.status === 'connected').map((i) => i.name),
  );
  const visibleStarters = CHAT_STARTERS.filter(
    (s) => !s.requiresIntegration || connectedIntegrationNames.has(s.requiresIntegration),
  );

  // Before your first conversation, the empty chat welcomes you; later it just asks.
  // Until the list of conversations loads, nobody can tell, so it asks.
  const firstVisit = sessionsLoaded && sessions.length === 0 && !isPastSession;
  const starters = firstVisit ? FIRST_VISIT_STARTERS : visibleStarters;
  let welcomeTitle = 'What would you like to do?';
  if (isPastSession) welcomeTitle = 'No messages in this conversation';
  else if (firstVisit) welcomeTitle = 'Welcome. Hachi is ready';

  const handleDeleteSession = (session: Session) => {
    if (dataMode !== 'live') {
      showToast('Session deletion is available in live mode only', 'blocked');
      return;
    }
    setDeleting(session);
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

  return (
    <div className={isAsideShown ? [styles.root, styles.withAside].join(' ') : styles.root}>
      {/* ---- header ---- */}
      {/* A phone has no room for the header: New chat and the header's actions go to the
          top bar, and conversations are listed in the menu. */}
      {isMobile ? (
        <TopBarActions>
          <RoundIconButton icon="plus" label="New chat" onClick={startConversation} />
          {headerActions}
        </TopBarActions>
      ) : (
        <div className={styles.header}>
          {/* Session title: click to open the session picker */}
          <div className={styles.titleWrap}>
            <button
              ref={pickerButton}
              type="button"
              className={['hachi-session-title-btn', styles.sessionTitleButton]
                .filter(Boolean)
                .join(' ')}
              aria-controls={pickerOpen ? 'recent-sessions' : undefined}
              aria-expanded={pickerOpen}
              onClick={() => setPickerOpen((v) => !v)}
              // Names the action as well as the session; the bare label told users nothing
              // about the picker, and a new chat's title would repeat the New chat button.
              // Keeps the full title, which the 320px maxWidth truncates.
              aria-label={`${sessionLabel}: switch conversation`}
              title={`${sessionLabel}: switch conversation`}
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
                triggerRef={pickerButton}
                sessions={sessions}
                activeId={pastId ?? activeSessionId ?? null}
                onSwitch={selectConversation}
                onDelete={handleDeleteSession}
                onCleanupEmpty={handleCleanupEmpty}
                onClose={() => setPickerOpen(false)}
              />
            )}
          </div>
          <button type="button" className={styles.newChat} onClick={startConversation}>
            <Icon name="plus" size={16} />
            New chat
          </button>
          {headerActions && <div className={styles.headerActions}>{headerActions}</div>}
        </div>
      )}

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
            onClick={() => navigate({ to: '/' })}
          >
            Back to current conversation
          </button>
        </div>
      )}

      {/* ---- transcript scroll area ---- */}
      <div className={styles.transcript}>
        {aside && (
          <div
            className={styles.aside}
            data-shown={isAsideShown ? 'true' : 'false'}
            aria-hidden={isAsideShown ? undefined : true}
          >
            {aside}
          </div>
        )}
        {isAway && inContext && (
          <JumpToLatest
            onClick={jumpToEnd}
            label="↓ Hachi needs your answer"
            ariaLabel="Hachi needs your answer. Go to the request"
          />
        )}
        {isAway && !inContext && !chatEmpty && (
          <JumpToLatest onClick={jumpToEnd} label="↓ New reply" />
        )}
        <div
          ref={scrollRef}
          onScroll={chatEmpty ? undefined : onScroll}
          className={['hachi-scroll', styles.scrollArea].filter(Boolean).join(' ')}
        >
          <div ref={contentRef} className={styles.transcriptColumn}>
            {/* ---- empty / welcome state ---- */}
            {loadingHistory && <PendingCard label="Loading conversation..." />}
            {chatEmpty && !loadingHistory && (
              <div className={styles.welcome}>
                <HachiMascot state={state} pose="sitting" reduceMotion />
                <div>
                  <h1 className={styles.welcomeTitle}>{welcomeTitle}</h1>
                  {!isPastSession && (
                    <div className={styles.welcomeSubtitle}>
                      {firstVisit && 'Ask for anything below. '}Hachi works on your machine and asks
                      before anything risky.
                    </div>
                  )}
                </div>
                {/* Task starters wait for Hachi's reply or your draft; later ones need their integration */}
                {!isPastSession && (firstVisit || (!startBlocked && starters.length > 0)) && (
                  <div className={styles.starterRow}>
                    {!startBlocked &&
                      starters.map((s) => (
                        <StarterButton
                          key={s.label}
                          label={s.label}
                          icon={s.icon}
                          onClick={() => startTask(s.text)}
                        />
                      ))}
                    {firstVisit && (
                      <StarterButton label="Connect your apps" icon="plug" onClick={openSetup} />
                    )}
                  </div>
                )}
              </div>
            )}

            {/* ---- message list (plain, memoized; capped at 400 messages) ---- */}
            {!chatEmpty && (
              <div className={styles.messageList}>
                {messages.map((msg, idx) => {
                  const editable = canEditMessage(msg, editView);
                  const isLast = idx === messages.length - 1;
                  const streamingThis = msg.replyTurn ? isWorking(msg) : isLast && isStreamingLast;
                  const rateTurnId = msg.role === 'hachi' ? (msg.replyTurn?.id ?? null) : null;
                  const turnRating = rateTurnId ? turnRatings[rateTurnId] : undefined;
                  return (
                    // `contain: content` on the streaming row bounds its reflow/paint
                    // so the growing text never re-lays-out the messages above it.
                    <div key={msg.id} className={streamingThis ? styles.streamingRow : undefined}>
                      <MessageItem
                        msg={msg}
                        isLast={isLast}
                        isStreaming={streamingThis}
                        operator={operator}
                        onRetry={
                          isPastSession ||
                          (streaming && msg.error) ||
                          !canResend(messages[idx - 1], msg)
                            ? undefined
                            : retryMessage
                        }
                        onEdit={editable ? editMessage : undefined}
                        rating={turnRating?.rating ?? null}
                        ratingPending={rateTurnId ? pendingRatings.has(rateTurnId) : false}
                        onRate={turnRating ? handleRateTurn : undefined}
                      />
                    </div>
                  );
                })}
              </div>
            )}

            {/* ---- in-context leash prompt ---- */}
            {inContext && (
              <div key={inContext.approvalId} className={styles.leashRow}>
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
        <div className={styles.composerSlot}>
          <ConversationComposer
            // A phone has no picker; its conversations are in the menu.
            onOpenSessionsPicker={isMobile ? undefined : () => setPickerOpen(true)}
            isCompact={isMobile}
            onStartContinuous={() => setContinuousOpen(true)}
            gatewayReady={gatewayVoiceReady ?? false}
          />
        </div>
      )}

      {deleting && (
        <DeleteConversationDialog
          session={deleting}
          onDeleted={() => {
            if (deleting.id === sessionParam) void navigate({ to: '/', replace: true });
          }}
          onClose={() => setDeleting(null)}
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
