import React, { useState, useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowUp, Mic, AlertTriangle, FileText, Globe, ChevronDown } from 'lucide-react';
import { useTranslation } from '@/hooks/useTranslation';
import { usePushToTalk } from '@/hooks/usePushToTalk';
import { AbdmLogo } from '@/assets/AbdmLogo';
import { LoadingIndicator } from '@/components/LoadingIndicator';
import { AbhaProfile } from '@/types/abha';
import '@/styles/screen_d_chatbot.css';

interface ChatMessage {
  id: string;
  role: 'assistant' | 'patient';
  text: string;
  textEnglish?: string;
  audioBase64?: string;
  isStreaming?: boolean;
}

interface TouchOptionItem {
  id: string;
  title: string;
  subtitle?: string;
  value: string;
}

interface ScreenD_ChatbotProps {
  profile?: AbhaProfile | null;
  attachedDocument?: any;
  onBack?: () => void;
  onAuthExpired?: () => void;
}

export const ScreenD_Chatbot: React.FC<ScreenD_ChatbotProps> = ({
  profile,
  attachedDocument,
  onBack,
  onAuthExpired,
}) => {
  const navigate = useNavigate();
  const { t, language, setLanguage, supportedLanguages } = useTranslation();
  const [turnError, setTurnError] = useState<string | null>(null);
  const [isSpeaking, setIsSpeaking] = useState<boolean>(false);
  const [isLangMenuOpen, setIsLangMenuOpen] = useState<boolean>(false);

  // Patient identification from active session
  const [activeSessionId, setActiveSessionId] = useState('');
  const patientId = profile?.patientId || '';

  // Active language object for header display
  const currentLangObj = supportedLanguages.find((l) => l.code === language) || {
    code: 'hi',
    name: 'Hindi',
    nativeName: 'हिन्दी',
  };

  // Local Chat state
  const [messages, setMessages] = useState<ChatMessage[]>(() => [
    {
      id: 'msg_welcome',
      role: 'assistant',
      text: '',
    },
  ]);
  const [isHydratingConversation, setIsHydratingConversation] = useState(true);
  const [restoreFailed, setRestoreFailed] = useState(false);
  const [restoreAttempt, setRestoreAttempt] = useState(0);
  const conversationBlocked = isHydratingConversation || restoreFailed;

  // Rehydrate full dialogue history and active patient from Kiosk DB on page mount / refresh
  useEffect(() => {
    const controller = new AbortController();
    const hydrateFromKioskDb = async () => {
      try {
        const res = await fetch('/api/v1/kiosk/session', { signal: controller.signal });
        if (controller.signal.aborted) return;
        if (res.status === 401) {
          onAuthExpired?.();
          return;
        }
        if (!res.ok) throw new Error('Interview restore request failed');
        const data = await res.json();
        if (controller.signal.aborted) return;
        if (data.authenticated === false) {
          onAuthExpired?.();
          return;
        }
        if (data.authenticated !== true || !data.session_id || !Array.isArray(data.messages)) {
          throw new Error('Incomplete interview history');
        }
        if (data.status === 'COMPLETED') {
          setIsCompleted(true);
          if (data.urgent_message) setRedFlagWarning(data.urgent_message);
          if (data.review_id && !data.urgent_message) {
            navigate(`/consultation/review/${data.review_id}`, { replace: true });
            return;
          }
          setReviewId(data.review_id || null);
          setReviewSaved(Boolean(data.review_id && !data.pending_review));
          setSaveFailed(Boolean(data.pending_review));
        }
        setActiveSessionId(data.session_id);
        if (data.messages.length > 0) {
          setMessages(
            data.messages.map((m: any) => ({
              id: m.id,
              role: m.role,
              text: m.text,
              textEnglish: m.textEnglish,
              audioBase64: m.audioBase64,
            }))
          );

          // Restore question-specific touch options from last assistant message
          const lastBotMsg = [...data.messages].reverse().find(
            (m: any) => m.role === 'assistant'
          );
          if (lastBotMsg) {
            setPills(
              (lastBotMsg.touch_options || []).slice(0, 4).map((opt: any) => ({
                id: opt.id,
                title: opt.label || opt.value,
                value: opt.value || opt.label,
              }))
            );
          }
        }
      } catch {
        if (!controller.signal.aborted) setRestoreFailed(true);
      } finally {
        if (!controller.signal.aborted) setIsHydratingConversation(false);
      }
    };

    hydrateFromKioskDb();
    return () => controller.abort();
  }, [navigate, onAuthExpired, restoreAttempt]);

  const retryRestore = () => {
    setRestoreFailed(false);
    setIsHydratingConversation(true);
    setRestoreAttempt(attempt => attempt + 1);
  };

  // Dynamic touch pills
  const [pills, setPills] = useState<TouchOptionItem[]>(() => [
    { id: 'opt_fever', title: t('chatbot_opt_fever'), subtitle: t('chatbot_symptom_tag'), value: t('chatbot_opt_fever') },
    { id: 'opt_headache', title: t('chatbot_opt_headache'), subtitle: t('chatbot_symptom_tag'), value: t('chatbot_opt_headache') },
    { id: 'opt_stomach', title: t('chatbot_opt_stomach'), subtitle: t('chatbot_symptom_tag'), value: t('chatbot_opt_stomach') },
    { id: 'opt_chest', title: t('chatbot_opt_chest'), subtitle: t('chatbot_symptom_tag'), value: t('chatbot_opt_chest') },
  ]);

  // Only reset default pills if conversation hasn't started yet
  useEffect(() => {
    if (messages.length <= 1) {
      setPills([
        { id: 'opt_fever', title: t('chatbot_opt_fever'), subtitle: t('chatbot_symptom_tag'), value: t('chatbot_opt_fever') },
        { id: 'opt_headache', title: t('chatbot_opt_headache'), subtitle: t('chatbot_symptom_tag'), value: t('chatbot_opt_headache') },
        { id: 'opt_stomach', title: t('chatbot_opt_stomach'), subtitle: t('chatbot_symptom_tag'), value: t('chatbot_opt_stomach') },
        { id: 'opt_chest', title: t('chatbot_opt_chest'), subtitle: t('chatbot_symptom_tag'), value: t('chatbot_opt_chest') },
      ]);
    }
  }, [language, messages.length, t]);


  const [inputMessage, setInputMessage] = useState<string>('');
  const [isProcessingTurn, setIsProcessingTurn] = useState<boolean>(false);
  const [isCompleted, setIsCompleted] = useState<boolean>(false);
  const [reviewId, setReviewId] = useState<string | null>(null);
  const [reviewSaved, setReviewSaved] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);
  const [isSavingSummary, setIsSavingSummary] = useState(false);
  const [redFlagWarning, setRedFlagWarning] = useState<string | null>(null);

  // Audio queue & player ref for continuous streaming Sarvam voice playback (<700ms TTFA)
  const audioPlayerRef = useRef<HTMLAudioElement | null>(null);
  const audioQueueRef = useRef<string[]>([]);
  const isPlayingAudioRef = useRef<boolean>(false);
  const chatBottomRef = useRef<HTMLDivElement | null>(null);

  // Auto-scroll to bottom of conversation
  useEffect(() => {
    chatBottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, isProcessingTurn]);

  // Stop currently playing audio and drain queue
  const stopAudio = () => {
    audioQueueRef.current = [];
    if (audioPlayerRef.current) {
      audioPlayerRef.current.pause();
      audioPlayerRef.current = null;
    }
    isPlayingAudioRef.current = false;
    setIsSpeaking(false);
  };

  // Play next audio chunk in FIFO queue
  const playNextAudioChunk = () => {
    if (audioQueueRef.current.length === 0) {
      isPlayingAudioRef.current = false;
      setIsSpeaking(false);
      return;
    }

    const nextBase64 = audioQueueRef.current.shift();
    if (!nextBase64) {
      playNextAudioChunk();
      return;
    }

    try {
      const audio = new Audio(`data:audio/wav;base64,${nextBase64}`);
      audioPlayerRef.current = audio;
      isPlayingAudioRef.current = true;
      setIsSpeaking(true);

      audio.onended = () => {
        playNextAudioChunk();
      };
      audio.onerror = (e) => {
        console.warn('Audio chunk playback error, continuing next chunk', e);
        playNextAudioChunk();
      };
      audio.play().catch((err) => {
        console.warn('Audio play request interrupted', err);
        playNextAudioChunk();
      });
    } catch (err) {
      console.warn('Audio instantiation error', err);
      playNextAudioChunk();
    }
  };

  // Enqueue synthesized audio chunk from SSE stream
  const enqueueAudioChunk = (audioBase64?: string) => {
    if (!audioBase64) return;
    audioQueueRef.current.push(audioBase64);
    if (!isPlayingAudioRef.current) {
      playNextAudioChunk();
    }
  };

  // Central Server-Sent Events (SSE) streaming turn dispatcher
  const submitTurn = async (audioBlob?: Blob, textInput?: string, optionId?: string) => {
    if (isProcessingTurn || isCompleted || conversationBlocked) return;
    if (!patientId || !activeSessionId) {
      setTurnError('Your patient session is missing. Please sign in again before continuing.');
      return;
    }
    setIsProcessingTurn(true);
    setTurnError(null);

    // Stop any previous speech playback on new turn
    stopAudio();

    // Show the user's turn while the backend processes it.
    const tempUserText = textInput || (audioBlob ? `🎤 ${t('chatbot_transcribing')}` : (optionId ? optionId : t('chatbot_option_selected')));
    const userMsgId = `msg_user_${Date.now()}`;

    setMessages((prev) => [...prev, { id: userMsgId, role: 'patient', text: tempUserText }]);

    let activeBotMsgId: string | null = null;
    let pendingReviewId: string | null = null;
    let urgent = false;
    const previousPills = pills;
    try {
      const formData = new FormData();
      if (audioBlob) {
        formData.append('audio_file', audioBlob, 'patient_recording.wav');
      }
      if (textInput) {
        formData.append('text_response', textInput);
      }
      if (optionId) {
        formData.append('selected_option_id', optionId);
      }
      formData.append('session_id', activeSessionId);
      formData.append('patient_id', patientId);
      formData.append('language', language);
      formData.append('hospital_type', 'allopathy');
      formData.append('max_turns', '10');

      // One submission only: service failures must not replay the turn on an alias.
      let receivedDone = false;

      try {
        let response = await fetch('/api/v1/dialogue/stream-turn', {
          method: 'POST',
          body: formData,
        });

        if (response.status === 401) {
          onAuthExpired?.();
          return;
        }
        if (!response.ok) {
          const failure = await response.json().catch(() => null);
          const error = failure?.error;
          throw new Error(error?.message ? `${error.message}${error.request_id ? ` (Reference: ${error.request_id})` : ''}` : `Server error: HTTP ${response.status}`);
        }
        if (!response.body) throw new Error('The server returned no interview stream.');
        {
          const reader = response.body.getReader();
          const decoder = new TextDecoder('utf-8');
          let buffer = '';

          while (true) {
            const { value, done } = await reader.read();
            if (done) break;

            buffer += decoder.decode(value, { stream: true });
            const blocks = buffer.split('\n\n');
            buffer = blocks.pop() || '';

            for (const block of blocks) {
              const trimmedBlock = block.trim();
              if (!trimmedBlock) continue;

              for (const line of trimmedBlock.split('\n')) {
                if (line.startsWith('data:')) {
                  const jsonStr = line.replace(/^data:\s*/, '').trim();
                  if (!jsonStr) continue;

                  const evt = JSON.parse(jsonStr);
                  handleSseEvent(evt);
                }
              }
            }
          }
        }
        if (!receivedDone) throw new Error('The connection ended before the interview turn completed. Please try again.');
      } catch (streamErr) {
        throw streamErr;
      }

      // Handle individual SSE events emitted by streaming orchestrator
      function handleSseEvent(evt: any) {
        const eventType = evt.event;

        switch (eventType) {
          case 'transcription': {
            // Update user message with transcribed speech
            const transcribedText = evt.native || evt.english;
            if (transcribedText) {
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === userMsgId
                    ? { ...m, text: transcribedText, textEnglish: evt.english }
                    : m
                )
              );
            }
            break;
          }

          case 'text_chunk': {
            // Stream question text into assistant bubble in real-time
            const newText = evt.text || '';
            const englishText = evt.english_text || '';

            if (!activeBotMsgId) {
              activeBotMsgId = `msg_bot_${Date.now()}`;
              const newBotMsg: ChatMessage = {
                id: activeBotMsgId,
                role: 'assistant',
                text: newText,
                textEnglish: englishText,
                isStreaming: true,
              };
              setMessages((prev) => [...prev, newBotMsg]);
            } else {
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === activeBotMsgId
                    ? { ...m, text: newText, textEnglish: englishText, isStreaming: true }
                    : m
                )
              );
            }
            break;
          }

          case 'localized_text': {
            // The stream may first render the English LLM answer, then replace
            // it with Sarvam's native-language translation once available.
            const localizedText = evt.text || '';
            if (localizedText && activeBotMsgId) {
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === activeBotMsgId
                    ? { ...m, text: localizedText, textEnglish: evt.english_text || m.textEnglish, isStreaming: true }
                    : m
                )
              );
            }
            break;
          }

          case 'audio_chunk': {
            // Streamed synthesized Sarvam speech audio (<700ms TTFA)
            if (evt.audio_base64) {
              enqueueAudioChunk(evt.audio_base64);
            }
            break;
          }

          case 'touch_options': {
            // Update quick suggestion pills
            if (Array.isArray(evt.touch_options)) {
              const newPills: TouchOptionItem[] = evt.touch_options.slice(0, 4).map((opt: any) => ({
                id: opt.id,
                title: opt.label || opt.value,
                value: opt.value || opt.label,
              }));
              setPills(newPills);
            }
            break;
          }

          case 'red_flag': {
            urgent = true;
            setIsCompleted(true);
            setRedFlagWarning(evt.message || t('chatbot_critical_alert'));
            break;
          }

          case 'saving_summary': {
            pendingReviewId = evt.review_id;
            setReviewId(pendingReviewId);
            setIsCompleted(true);
            setIsSavingSummary(true);
            break;
          }

          case 'summary': {
            if (evt.closing_message) {
              if (!activeBotMsgId) {
                activeBotMsgId = `msg_bot_${Date.now()}`;
                setMessages((prev) => [
                  ...prev,
                  { id: activeBotMsgId!, role: 'assistant', text: evt.closing_message },
                ]);
              } else {
                setMessages((prev) =>
                  prev.map((m) =>
                    m.id === activeBotMsgId ? { ...m, text: evt.closing_message, isStreaming: false } : m
                  )
                );
              }
            }
            if (evt.closing_audio_base64) {
              enqueueAudioChunk(evt.closing_audio_base64);
            }
            break;
          }

          case 'error': {
            throw new Error(`${evt.message || 'The interview service failed.'}${evt.request_id ? ` (Reference: ${evt.request_id})` : ''}`);
          }

          case 'done': {
            receivedDone = true;
            if (evt.is_completed) {
              setIsCompleted(true);
              if (evt.review_id) {
                setReviewSaved(true);
                if (!urgent) navigate(`/consultation/review/${evt.review_id}`, { replace: true });
              }
            }
            if (activeBotMsgId) {
              setMessages((prev) =>
                prev.map((m) => (m.id === activeBotMsgId ? { ...m, isStreaming: false } : m))
              );
            }
            break;
          }

          default:
            break;
        }
      }

    } catch (err: any) {
      if (pendingReviewId) {
        setSaveFailed(true);
      } else {
        setTurnError(err instanceof Error ? err.message : 'This turn could not be completed. Please try again.');
        if (!urgent) {
          setMessages((prev) => prev.filter((m) => m.id !== userMsgId && m.id !== activeBotMsgId));
          setPills(previousPills);
          stopAudio();
          if (textInput) setInputMessage(textInput);
        }
      }
    } finally {
      setIsSavingSummary(false);
      setIsProcessingTurn(false);
    }
  };

  const { isRecording, isProcessing: isVoiceProcessing, startRecording, stopRecording } = usePushToTalk({
    onAudioReady: async (result) => {
      if (result.blob) {
        await submitTurn(result.blob);
      }
    },
  });

  const handleMicClick = () => {
    if (isRecording) {
      stopRecording();
    } else {
      startRecording();
    }
  };

  const handleTextSubmit = (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const trimmed = inputMessage.trim();
    if (!trimmed || isProcessingTurn || conversationBlocked) return;
    setInputMessage('');
    submitTurn(undefined, trimmed, undefined);
  };

  const handlePillClick = (pill: TouchOptionItem) => {
    if (isProcessingTurn || isCompleted || conversationBlocked) return;
    submitTurn(undefined, pill.title, pill.id);
  };

  const retrySave = async () => {
    if (!reviewId || isSavingSummary) return;
    setSaveFailed(false);
    setIsSavingSummary(true);
    try {
      const response = await fetch(`/api/v1/patient/history/visits/${reviewId}/save`, { method: 'POST' });
      if (response.status === 401) {
        onAuthExpired?.();
      } else if (!response.ok) {
        setSaveFailed(true);
      } else {
        setReviewSaved(true);
        if (!redFlagWarning) navigate(`/consultation/review/${reviewId}`, { replace: true });
      }
    } catch {
      setSaveFailed(true);
    } finally {
      setIsSavingSummary(false);
    }
  };

  const handleBack = () => {
    stopAudio();
    if (onBack) {
      onBack();
    } else {
      navigate('/profile');
    }
  };

  return (
    <div className="figma-chatbot-screen">
      {/* 1. TOP HEADER (Back Button, Center Logo, Language Switcher, Right ABDM Emblem) */}
      <header className="figma-chatbot-header">
        <button
          onClick={handleBack}
          className="figma-chatbot-back-btn"
          title={t('back_to_profile')}
          aria-label={t('back_to_profile')}
        >
          <div className="figma-chatbot-bar" style={{ width: '32px' }} />
          <div className="figma-chatbot-bar" style={{ width: '52px' }} />
          <div className="figma-chatbot-bar" style={{ width: '13px' }} />
        </button>

        <div className="figma-chatbot-logo" onClick={() => navigate('/profile')}>
          <span className="figma-chatbot-logo-text">MediKiosk</span>
        </div>

        <div className="figma-chatbot-header-actions">
          {/* Active Language Switcher Dropdown */}
          <div className="figma-chatbot-lang-container">
            <button
              type="button"
              className="figma-chatbot-lang-btn"
              onClick={() => setIsLangMenuOpen(!isLangMenuOpen)}
              title="Change Language"
            >
              <Globe size={18} color="#34C759" />
              <span>{currentLangObj.name} ({currentLangObj.nativeName})</span>
              <ChevronDown size={15} color="#64748b" />
            </button>

            {isLangMenuOpen && (
              <div className="figma-chatbot-lang-menu">
                {supportedLanguages.map((l) => (
                  <div
                    key={l.code}
                    className={`figma-chatbot-lang-item ${language === l.code ? 'active' : ''}`}
                    onClick={() => {
                      setLanguage(l.code);
                      setIsLangMenuOpen(false);
                    }}
                  >
                    <span className="figma-chatbot-lang-item-name">{l.name}</span>
                    <span className="figma-chatbot-lang-item-native">{l.nativeName}</span>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="figma-chatbot-abdm">
            <AbdmLogo size={90} />
          </div>
        </div>
      </header>

      {/* 2. CHAT STREAM DIALOGUE AREA */}
      <main className="figma-chatbot-dialogue-area" aria-busy={isProcessingTurn || isHydratingConversation}>
        {attachedDocument && (
          <div className="figma-chatbot-attached-badge">
            <FileText size={16} />
            <span>{t('chatbot_attached_doc')} {attachedDocument.name || 'Clinical Prescription'}</span>
          </div>
        )}

        {isHydratingConversation ? (
          <div className="figma-chatbot-bubble-bot figma-chatbot-typing">
            <LoadingIndicator label={t('chatbot_processing')} size="small" />
          </div>
        ) : restoreFailed ? (
          <div role="alert" className="figma-chatbot-redflag">
            <AlertTriangle size={24} />
            <div>
              <p>Your interview could not be restored.</p>
              <button type="button" className="figma-chatbot-btn-finish" onClick={retryRestore}>
                {t('visit_retry')}
              </button>
            </div>
          </div>
        ) : messages.map((msg) => (
          <div
            key={msg.id}
            className={msg.role === 'assistant' ? 'figma-chatbot-bubble-bot' : 'figma-chatbot-bubble-patient'}
          >
            {msg.id === 'msg_welcome' && <h2 className="figma-chatbot-bot-title">{t('chatbot_hello')}</h2>}
            <p className="figma-chatbot-bot-text">
              {msg.id === 'msg_welcome' ? t('chatbot_start_prompt') : msg.text}
              {msg.isStreaming && <span className="figma-chatbot-stream-cursor" />}
            </p>
            {msg.role === 'assistant' && isSpeaking && (
              <div
                className="figma-chatbot-speaking-badge"
                onClick={stopAudio}
                title="Click to mute"
              >
                <span className="figma-chatbot-audio-wave" aria-hidden="true"><i /><i /><i /></span>
                <span>{t('chatbot_ai_speaking')}</span>
              </div>
            )}
          </div>
        ))}

        {isProcessingTurn && !isSavingSummary && !redFlagWarning && !isSpeaking && !messages.some((message) => message.role === 'assistant' && message.isStreaming) && (
          <div className="figma-chatbot-bubble-bot figma-chatbot-typing" aria-label={t('chatbot_processing')}>
            <LoadingIndicator label={t('chatbot_processing')} />
          </div>
        )}

        {/* Emergency Red Flag Alert Notification */}
        {turnError && (
          <div role="alert" className="figma-chatbot-redflag">
            <AlertTriangle size={20} />
            <div>
              <strong>Interview turn could not be completed</strong>
              <div>{turnError}</div>
              <div>Please try again after the service issue is resolved, or ask the kiosk operator for help.</div>
            </div>
          </div>
        )}

        {redFlagWarning && (
          <div className="figma-chatbot-redflag-alert" role="alert">
            <AlertTriangle size={26} color="#dc2626" />
            <div>
              <div className="figma-chatbot-redflag-title">{t('chatbot_critical_alert')}</div>
              <div className="figma-chatbot-redflag-desc">{redFlagWarning}</div>
            </div>
          </div>
        )}

        {isSavingSummary && (
          <div className="figma-chatbot-summary-card">
            <LoadingIndicator label={t('visit_saving')} size="small" />
          </div>
        )}
        {saveFailed && (
          <div className="figma-chatbot-summary-card">
            <p role="alert">{t('visit_save_failed')}</p>
            <button type="button" className="figma-chatbot-btn-finish" onClick={retrySave}>{t('visit_retry_save')}</button>
          </div>
        )}
        {isCompleted && redFlagWarning && (
          <div className="figma-chatbot-summary-actions">
            {reviewSaved && reviewId && <button type="button" className="figma-chatbot-btn-finish"
              onClick={() => navigate(`/consultation/review/${reviewId}`)}>{t('visit_title')}</button>}
            <button type="button" className="figma-chatbot-btn-finish" onClick={handleBack}>{t('back_to_profile')}</button>
          </div>
        )}

        <div ref={chatBottomRef} />
      </main>

      {/* 3. QUICK-SELECT SUGGESTION PILLS */}
      {!isCompleted && !isProcessingTurn && !conversationBlocked && pills.length > 0 && (
        <section className="figma-chatbot-pills-row" aria-label="Quick symptom options">
          {pills.map((pill) => (
            <button
              key={pill.id}
              className="figma-chatbot-pill-btn"
              onClick={() => handlePillClick(pill)}
            >
              <span className="figma-chatbot-pill-title">{pill.title}</span>
              {pill.subtitle && <span className="figma-chatbot-pill-subtitle">{pill.subtitle}</span>}
            </button>
          ))}
        </section>
      )}

      {/* 4. MESSAGE INPUT BAR */}
      {!isCompleted && (
        <form className="figma-chatbot-input-bar" onSubmit={handleTextSubmit}>
          <input
            type="text"
            className="figma-chatbot-input-field"
            placeholder={t('chatbot_message_placeholder')}
            value={inputMessage}
            onChange={(e) => setInputMessage(e.target.value)}
            disabled={isProcessingTurn || isRecording || conversationBlocked}
          />
          <button
            type="submit"
            className="figma-chatbot-send-btn"
            disabled={!inputMessage.trim() || isProcessingTurn || conversationBlocked}
            aria-label="Send message"
          >
            <ArrowUp size={22} strokeWidth={3} />
          </button>
        </form>
      )}

      {/* 5. BOTTOM MICROPHONE SECTION */}
      {!isCompleted && (
        <footer className="figma-chatbot-mic-section">
          <div className={`figma-chatbot-mic-label ${isRecording ? 'recording' : ''}`}>
            {isRecording
              ? t('chatbot_listening')
              : isVoiceProcessing
                ? <LoadingIndicator label={t('chatbot_transcribing')} size="small" />
                : isProcessingTurn || isHydratingConversation
                  ? <LoadingIndicator label={t('chatbot_processing')} size="small" />
                  : t('chatbot_tap_to_speak')}
          </div>

          <button
            type="button"
            className={`figma-chatbot-mic-btn ${isRecording ? 'recording' : ''}`}
            onClick={handleMicClick}
            disabled={isProcessingTurn || conversationBlocked}
            aria-label={t('chatbot_tap_to_speak')}
          >
            <Mic className="figma-chatbot-mic-icon" />
          </button>
        </footer>
      )}
    </div>
  );
};

export default ScreenD_Chatbot;
