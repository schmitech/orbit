import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import {
  ArrowUp,
  Check,
  ChevronDown,
  ChevronUp,
  CornerDownRight,
  Copy,
  Edit2,
  MoreHorizontal,
  RotateCcw,
  ThumbsDown,
  ThumbsUp,
  X
} from 'lucide-react';
import { Message as MessageType } from '../types';
import type { AllowedModel } from '../types';
import { MarkdownRenderer } from './markdown';
import { debugError } from '../utils/debug';
import { getEnableFeedbackButtons, getEnableConversationThreads, getEnableAutocomplete, getIsAuthConfigured } from '../utils/runtimeConfig';
import { useAutocomplete } from '../hooks/useAutocomplete';
import { resolveAutocompleteSupport } from '../utils/adapterAutocomplete';
import { AudioPlayer } from './AudioPlayer';
import { ImageDisplay } from './ImageDisplay';
import { VideoDisplay } from './VideoDisplay';
import { DocumentDisplay } from './DocumentDisplay';
import { ConfirmationModal } from './ConfirmationModal';
import { sanitizeMessageContent, truncateLongContent } from '../utils/contentValidation';
import { AppConfig } from '../utils/config';
import { useTheme } from '../contexts/ThemeContext';
import { useIsAuthenticated } from '../hooks/useIsAuthenticated';
import { useSkills } from '../hooks/useSkills';
import { useLoginPromptStore } from '../stores/loginPromptStore';
import { useChatStore } from '../stores/chatStore';
import { ModelsService } from '../services/modelsService';
import { KeyCap, SkillPicker } from './SkillPicker';
import { ModelPickerButton } from './ModelPickerButton';
import { EffortPickerButton } from './EffortPickerButton';
import { useEffortSelection } from '../hooks/useEffortSelection';
import { FileChip } from './FileChip';
import { FeedbackCommentBox } from './FeedbackCommentBox';
import { StreamingDots } from './StreamingDots';
import { FeedbackThanks } from './FeedbackThanks';

interface MessageProps {
  message: MessageType;
  onRegenerate?: (messageId: string) => void;
  onEdit?: (messageId: string, newContent: string) => void;
  onStartThread?: (messageId: string, sessionId: string) => void;
  onClearThread?: (messageId: string, threadId: string) => Promise<void> | void;
  onSendThreadMessage?: (threadId: string, parentMessageId: string, content: string, skill?: string, model?: string, effort?: string) => Promise<void> | void;
  threadMessages?: MessageType[];
  sessionId?: string;
  isThreadSendDisabled?: boolean;
  availableModels?: AllowedModel[];
  defaultModel?: string | null;
  selectedModel?: string | null;
  assistantActions?: 'full' | 'copy';
}

const EMPTY_THREAD_REPLIES: MessageType[] = [];

const getImageMimeType = (format = 'png') => {
  const normalizedFormat = format.toLowerCase().replace(/^image\//, '');
  if (normalizedFormat === 'jpg') {
    return 'image/jpeg';
  }
  return `image/${normalizedFormat || 'png'}`;
};

const base64ToBlob = (base64: string, mimeType: string) => {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return new Blob([bytes], { type: mimeType });
};

const convertBlobToPng = async (blob: Blob) => {
  const url = URL.createObjectURL(blob);
  try {
    const image = new Image();
    image.decoding = 'async';
    const loadedImage = new Promise<HTMLImageElement>((resolve, reject) => {
      image.onload = () => resolve(image);
      image.onerror = () => reject(new Error('Failed to load generated image for clipboard copy'));
    });
    image.src = url;
    await loadedImage;

    const canvas = document.createElement('canvas');
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;

    const context = canvas.getContext('2d');
    if (!context) {
      throw new Error('Could not create canvas context for image clipboard copy');
    }

    context.drawImage(image, 0, 0);

    return await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob((pngBlob) => {
        if (pngBlob) {
          resolve(pngBlob);
        } else {
          reject(new Error('Could not encode generated image for clipboard copy'));
        }
      }, 'image/png');
    });
  } finally {
    URL.revokeObjectURL(url);
  }
};

const getGeneratedImageBlob = async (message: MessageType, adapterName?: string | null) => {
  const mimeType = getImageMimeType(message.imageFormat);
  if (message.image) {
    return base64ToBlob(message.image, mimeType);
  }

  if (!message.imageUrl) {
    return null;
  }

  const response = await fetch(message.imageUrl, {
    headers: adapterName ? { 'X-Adapter-Name': adapterName } : {},
  });

  if (!response.ok) {
    throw new Error(`Could not fetch generated image for clipboard copy: ${response.status}`);
  }

  const blob = await response.blob();
  return blob.type ? blob : new Blob([blob], { type: mimeType });
};

const getGeneratedImageFallbackText = (message: MessageType) => {
  if (message.imageUrl) {
    return new URL(message.imageUrl, window.location.origin).toString();
  }
  return message.imageRevisedPrompt || message.content;
};

function ThreadReplyFeedback({ reply }: { reply: MessageType }) {
  const { t } = useTranslation();
  const [isLoading, setIsLoading] = useState(false);
  const [showAcknowledgement, setShowAcknowledgement] = useState(false);
  const [showCommentBox, setShowCommentBox] = useState(false);
  const [isSubmittingComment, setIsSubmittingComment] = useState(false);
  const acknowledgementTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const submitFeedbackAction = useChatStore(state => state.submitFeedback);

  useEffect(() => {
    return () => {
      if (acknowledgementTimeoutRef.current) {
        clearTimeout(acknowledgementTimeoutRef.current);
      }
    };
  }, []);

  const flashAcknowledgement = () => {
    setShowAcknowledgement(true);
    if (acknowledgementTimeoutRef.current) {
      clearTimeout(acknowledgementTimeoutRef.current);
    }
    acknowledgementTimeoutRef.current = setTimeout(() => {
      setShowAcknowledgement(false);
      acknowledgementTimeoutRef.current = null;
    }, 2000);
  };

  const handleClick = async (type: 'up' | 'down') => {
    if (!reply.databaseMessageId || isLoading) return;
    const willActivate = reply.feedback !== type;
    const openingCommentBox = type === 'down' && willActivate;
    setIsLoading(true);
    try {
      const ok = await submitFeedbackAction(reply.id, type);
      if (!ok) return;
      if (openingCommentBox) {
        setShowAcknowledgement(false);
        setShowCommentBox(true);
      } else {
        setShowCommentBox(false);
        if (willActivate) {
          flashAcknowledgement();
        } else {
          setShowAcknowledgement(false);
        }
      }
    } catch (error) {
      debugError('Failed to submit thread reply feedback:', error);
    } finally {
      setIsLoading(false);
    }
  };

  const handleCommentSubmit = async (comment: string) => {
    if (!reply.databaseMessageId) return;
    setIsSubmittingComment(true);
    try {
      const ok = await submitFeedbackAction(reply.id, 'down', comment);
      // On failure keep the box open so the user doesn't lose their text.
      if (!ok) return;
      setShowCommentBox(false);
      flashAcknowledgement();
    } catch (error) {
      debugError('Failed to submit thread reply feedback comment:', error);
    } finally {
      setIsSubmittingComment(false);
    }
  };

  return (
    <div className="mt-0.5">
      <div className="flex items-center gap-0.5 text-gray-400 dark:text-[#8e8ea0]">
        <button
          onClick={() => handleClick('up')}
          disabled={isLoading || !reply.databaseMessageId}
          className={`rounded-md p-1.5 transition-colors ${isLoading || !reply.databaseMessageId ? 'opacity-50 cursor-not-allowed' : ''} ${reply.feedback === 'up' ? 'text-green-600 dark:text-green-400' : 'hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]'}`}
          title={t('message.feedback.good')}
          aria-label={t('message.feedback.good')}
        >
          <ThumbsUp className="h-4 w-4" />
        </button>
        <button
          onClick={() => handleClick('down')}
          disabled={isLoading || !reply.databaseMessageId}
          className={`rounded-md p-1.5 transition-colors ${isLoading || !reply.databaseMessageId ? 'opacity-50 cursor-not-allowed' : ''} ${reply.feedback === 'down' ? 'text-red-600 dark:text-red-400' : 'hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]'}`}
          title={t('message.feedback.poor')}
          aria-label={t('message.feedback.poor')}
        >
          <ThumbsDown className="h-4 w-4" />
        </button>
        {reply.feedback === 'down' && !showCommentBox && (
          <button
            type="button"
            onClick={() => setShowCommentBox(true)}
            className="inline-flex items-center rounded-md px-2 py-1 text-xs font-medium transition-colors hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]"
          >
            {reply.feedbackComment
              ? t('message.feedback.commentEdit')
              : t('message.feedback.commentPrompt')}
          </button>
        )}
        {showAcknowledgement && <FeedbackThanks />}
      </div>
      {reply.feedback === 'down' && showCommentBox && (
        <FeedbackCommentBox
          initialValue={reply.feedbackComment}
          onSubmit={handleCommentSubmit}
          onCancel={() => setShowCommentBox(false)}
          isSubmitting={isSubmittingComment}
        />
      )}
    </div>
  );
}

export function Message({
  message,
  onRegenerate,
  onEdit,
  onStartThread,
  onClearThread,
  onSendThreadMessage,
  threadMessages,
  sessionId,
  isThreadSendDisabled,
  availableModels = [],
  defaultModel = null,
  selectedModel = null,
  assistantActions = 'full',
}: MessageProps) {
  const { t } = useTranslation();
  const [isEditing, setIsEditing] = useState(false);
  const [editContent, setEditContent] = useState(message.content || '');
  const [isEditComposing, setIsEditComposing] = useState(false);
  const editTextareaRef = useRef<HTMLTextAreaElement>(null);
  const [copied, setCopied] = useState(false);
  const [isFeedbackLoading, setIsFeedbackLoading] = useState(false);
  const [showFeedbackAcknowledgement, setShowFeedbackAcknowledgement] = useState(false);
  const [showFeedbackCommentBox, setShowFeedbackCommentBox] = useState(false);
  const [isSubmittingFeedbackComment, setIsSubmittingFeedbackComment] = useState(false);
  const [threadInput, setThreadInput] = useState('');
  const [isThreadOpen, setIsThreadOpen] = useState(false);
  const [isSendingThreadMessage, setIsSendingThreadMessage] = useState(false);
  const [showThreadSkillPicker, setShowThreadSkillPicker] = useState(false);
  const [activeThreadSkillIndex, setActiveThreadSkillIndex] = useState(0);
  const [showClearThreadConfirmation, setShowClearThreadConfirmation] = useState(false);
  const [isClearingThread, setIsClearingThread] = useState(false);
  const [showThreadMenu, setShowThreadMenu] = useState(false);
  const [threadMenuPosition, setThreadMenuPosition] = useState<{ top: number; left: number } | null>(null);
  const threadMenuRef = useRef<HTMLDivElement>(null);
  const threadMenuButtonRef = useRef<HTMLButtonElement>(null);
  // Each thread manages its own model independently from the main input.
  // Initialized from the current global selection so it starts consistent.
  const [threadSelectedModel, setThreadSelectedModel] = useState<string | null>(
    () => selectedModel ?? defaultModel
  );
  const latestSelectedModelRef = useRef<string | null>(selectedModel);
  const prevThreadIdRef = useRef<string | null>(message.threadInfo?.thread_id || null);
  const threadTextareaRef = useRef<HTMLTextAreaElement>(null);
  // Holds the reply draft that was in the composer when the picker was opened
  // from the Skills affordance, so choosing a skill gives the draft back.
  const threadStashedDraftRef = useRef<string | null>(null);
  const threadComposerRef = useRef<HTMLDivElement>(null);
  const threadRepliesRef = useRef<HTMLDivElement>(null);
  const pendingThreadFocusRef = useRef(false);
  const prevThreadReplyCountRef = useRef(0);
  const prevThreadContentRef = useRef<string>('');
  const prevThreadStreamingRef = useRef(false);
  const shouldAutoScrollThreadRef = useRef(true);
  const prevIsSendingThreadMessageRef = useRef(false);
  const copiedTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const feedbackAcknowledgementTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const isAssistant = message.role === 'assistant';
  const showFullAssistantActions = assistantActions === 'full';
  const threadReplies = threadMessages ?? EMPTY_THREAD_REPLIES;
  const threadReplyCount = threadReplies.filter(msg => !(msg.role === 'assistant' && msg.isStreaming)).length;
  const threadHasStreaming = threadReplies.some(msg => msg.isStreaming);
  const isAuthenticated = useIsAuthenticated();
  const isGuest = getIsAuthConfigured() && !isAuthenticated;
  const currentConversation = useChatStore(state =>
    state.conversations.find(c => c.id === state.currentConversationId)
  );
  const hasGeneratedImage = Boolean((message.image || message.imageUrl) && isAssistant && !message.isStreaming);
  const hasGeneratedVideo = Boolean((message.video || message.videoUrl) && isAssistant && !message.isStreaming);
  const copyLabel = hasGeneratedImage ? t('message.copyImageLabel') : t('message.copyLabel');
  const threadsEnabled = getEnableConversationThreads();
  const threadCharLimit = AppConfig.maxMessageLength;
  const threadLimit = AppConfig.maxMessagesPerThread;
  const threadLimitReached = threadLimit !== null && threadReplyCount >= threadLimit;
  const threadLimitMessage = threadLimitReached
    ? (isGuest
        ? t('message.thread.limitReachedGuest', { count: threadLimit })
        : t('message.thread.limitReachedUser', { count: threadLimit }))
    : null;
  const { theme, isDark } = useTheme();
  const threadPlaceholder = t('message.thread.placeholder');
  const threadInputId = `thread-input-${message.id}`;
  const threadSkillHintBefore = t('messageInput.skillsHint.placeholderBeforeKey');
  const threadSkillHintAfter = t('messageInput.skillsHint.placeholderAfterKey');
  // The visible placeholder becomes an overlay so the "/" can be a keycap; the
  // real attribute keeps a plain-text hint for screen readers. Set below, once
  // it is known whether the thread exposes skills.
  const threadPlaceholderWithHint = `${threadPlaceholder} ${threadSkillHintBefore} / ${threadSkillHintAfter}`;
  const { skills, isLoading: skillsLoading, selectedSkill, selectSkill, clearSkill } = useSkills({
    adapterName: currentConversation?.adapterName,
    enabled: threadsEnabled && Boolean(message.threadInfo),
    selectionScopeKey: message.threadInfo?.thread_id || message.id,
  });
  // NL-example autocomplete is only meaningful once a thread exists (retrieved
  // data is already available there) — mirrors useSkills' own gating above,
  // and the main composer's restriction in MessageInput.
  const autocompleteEnabled = getEnableAutocomplete();
  const currentAdapterSupportsAutocomplete = resolveAutocompleteSupport(currentConversation?.adapterInfo);
  const {
    suggestions: threadSuggestions,
    selectedIndex: threadSuggestionIndex,
    setSelectedIndex: setThreadSuggestionIndex,
    selectNext: selectNextThreadSuggestion,
    selectPrevious: selectPreviousThreadSuggestion,
    clearSuggestions: clearThreadSuggestions,
    focusInputAfterSelection: focusThreadInputAfterSelection,
    suppressUntilQueryChange: suppressThreadUntilQueryChange
  } = useAutocomplete(threadInput, {
    enabled: autocompleteEnabled && threadsEnabled && Boolean(message.threadInfo),
    adapterName: currentConversation?.adapterName || null,
    sessionId: message.threadInfo?.thread_session_id || null,
    adapterSupportsAutocomplete: currentAdapterSupportsAutocomplete,
    skill: selectedSkill?.name || null,
    inputRef: threadTextareaRef
  });
  const hasThreadSuggestions = threadSuggestions.length > 0;
  const showThreadAutocompletePanel = hasThreadSuggestions && !showThreadSkillPicker;
  const activeThreadSuggestionIndex = threadSuggestionIndex >= 0 ? threadSuggestionIndex : 0;
  const activeThreadSuggestion = hasThreadSuggestions ? threadSuggestions[activeThreadSuggestionIndex] : null;
  const threadInlineSuggestion = useMemo(() => {
    if (!activeThreadSuggestion) {
      return null;
    }
    const suggestionText = activeThreadSuggestion.text || '';
    if (!threadInput) {
      return suggestionText;
    }
    if (suggestionText.toLowerCase().startsWith(threadInput.toLowerCase()) && suggestionText.length > threadInput.length) {
      return suggestionText.slice(threadInput.length);
    }
    return null;
  }, [activeThreadSuggestion, threadInput]);
  const renderThreadSuggestionText = useCallback((suggestionText: string) => {
    if (!threadInput || !suggestionText.toLowerCase().startsWith(threadInput.toLowerCase())) {
      return <span className="line-clamp-1 text-current">{suggestionText}</span>;
    }
    const typedPart = suggestionText.slice(0, threadInput.length);
    const completionPart = suggestionText.slice(threadInput.length);
    return (
      <span className="line-clamp-1">
        <span className="text-gray-500 dark:text-[#8e8ea0]">{typedPart}</span>
        <span className="font-semibold text-[#353740] dark:text-[#ececf1]">{completionPart}</span>
      </span>
    );
  }, [threadInput]);
  const normalizeThreadSuggestionText = useCallback((text: string) => text.replace(/\s+/g, ' ').trim(), []);
  const handleSelectThreadSuggestion = useCallback((text: string) => {
    const normalized = normalizeThreadSuggestionText(text);
    setThreadInput(normalized);
    clearThreadSuggestions();
    suppressThreadUntilQueryChange(normalized);
    focusThreadInputAfterSelection(normalized);
  }, [clearThreadSuggestions, focusThreadInputAfterSelection, normalizeThreadSuggestionText, suppressThreadUntilQueryChange]);
  const acceptThreadSuggestionByIndex = useCallback((index: number) => {
    if (index < 0) {
      return;
    }
    const suggestion = threadSuggestions[index] || threadSuggestions[0];
    if (suggestion) {
      handleSelectThreadSuggestion(suggestion.text);
    }
  }, [threadSuggestions, handleSelectThreadSuggestion]);
  const isThreadCaretAtInputEnd = useCallback(() => {
    const textarea = threadTextareaRef.current;
    if (!textarea) {
      return false;
    }
    return textarea.selectionStart === textarea.selectionEnd && textarea.selectionStart === threadInput.length;
  }, [threadInput]);
  // The thread composer selects skills via its own `useSkills` instance
  // (scoped per-thread), independent of the main composer's skill state that
  // ChatInterface uses to fetch `availableModels`. So the thread's model list
  // needs its own fetch keyed on its own selected skill, otherwise picking
  // "/image" or "/video" in a thread never updates the model dropdown.
  const [threadAvailableModels, setThreadAvailableModels] = useState<AllowedModel[]>(availableModels);
  const threadModelOptions = selectedSkill ? threadAvailableModels : availableModels;
  const threadEffort = useEffortSelection(threadModelOptions, threadSelectedModel);
  const prevThreadSkillNameRef = useRef<string | null>(selectedSkill?.name ?? null);
  useEffect(() => {
    // No skill selected in this thread — defer to the main composer's model
    // list (already fetched by ChatInterface for the base adapter).
    if (!selectedSkill) {
      // Only reset the model when a skill was just cleared — otherwise this
      // would clobber a model the user manually picked for an unskilled reply
      // every time `availableModels` identity changes.
      if (prevThreadSkillNameRef.current !== null) {
        queueMicrotask(() => {
          setThreadSelectedModel(availableModels.length > 0 ? (defaultModel ?? availableModels[0].name) : null);
        });
      }
      prevThreadSkillNameRef.current = null;
      return;
    }
    prevThreadSkillNameRef.current = selectedSkill.name;

    const adapterName = currentConversation?.adapterName;
    const skill = selectedSkill.name;
    let cancelled = false;

    async function loadThreadModels() {
      if (!adapterName) {
        setThreadAvailableModels([]);
        return;
      }
      try {
        const models = await ModelsService.listAdapterModels(adapterName, adapterName, skill);
        if (cancelled) return;
        setThreadAvailableModels(models);
        setThreadSelectedModel(models.length > 0 ? models[0].name : null);
      } catch {
        if (!cancelled) {
          setThreadAvailableModels([]);
          setThreadSelectedModel(null);
        }
      }
    }

    void loadThreadModels();
    return () => { cancelled = true; };
  }, [currentConversation?.adapterName, selectedSkill, availableModels, defaultModel]);

  const threadSkillQuery = threadInput.startsWith('/') ? threadInput.slice(1) : '';
  const normalizedThreadSkillQuery = threadSkillQuery.toLowerCase().replace(/-/g, ' ');
  const filteredThreadSkills = normalizedThreadSkillQuery
    ? skills.filter(skill =>
        skill.name.replace(/-/g, ' ').toLowerCase().includes(normalizedThreadSkillQuery) ||
        skill.description.toLowerCase().includes(normalizedThreadSkillQuery)
      )
    : skills;
  const safeActiveThreadSkillIndex =
    filteredThreadSkills.length > 0 ? Math.min(activeThreadSkillIndex, filteredThreadSkills.length - 1) : 0;
  const activeThreadSkill = filteredThreadSkills[safeActiveThreadSkillIndex] ?? null;
  const activeThreadSkillDisplayName = activeThreadSkill?.name.replace(/-/g, ' ') ?? '';
  const threadSkillInlineSuggestion =
    showThreadSkillPicker &&
    activeThreadSkill &&
    threadInput.startsWith('/') &&
    activeThreadSkillDisplayName.toLowerCase().startsWith(threadSkillQuery.toLowerCase()) &&
    activeThreadSkillDisplayName.length > threadSkillQuery.length
      ? activeThreadSkillDisplayName.slice(threadSkillQuery.length)
      : null;

  const forcedThemeClass =
    theme.mode === 'dark' ? 'dark' : theme.mode === 'light' ? 'light' : '';
  const syntaxTheme: 'dark' | 'light' = isDark ? 'dark' : 'light';

  const assistantMarkdownClass = useMemo(
    () =>
      ['message-markdown w-full min-w-0', 'prose prose-slate dark:prose-invert max-w-none', forcedThemeClass]
        .filter(Boolean)
        .join(' '),
    [forcedThemeClass]
  );

  const userMarkdownClass = useMemo(
    () =>
      ['message-markdown w-full min-w-0', 'prose max-w-none', forcedThemeClass]
        .filter(Boolean)
        .join(' '),
    [forcedThemeClass]
  );

  const mainMarkdownClassName = isAssistant ? assistantMarkdownClass : userMarkdownClass;
  const threadAssistantMarkdownClass = `${assistantMarkdownClass} text-sm leading-6`;
  const threadUserMarkdownClass = `${userMarkdownClass} text-sm leading-6`;

  useEffect(() => {
    if (!prevThreadIdRef.current && message.threadInfo?.thread_id) {
      setIsThreadOpen(true);
    }
    prevThreadIdRef.current = message.threadInfo?.thread_id || null;
  }, [message.threadInfo?.thread_id]);

  useEffect(() => {
    if (!message.threadInfo) {
      setTimeout(() => {
        setThreadInput('');
        setIsThreadOpen(false);
        setIsSendingThreadMessage(false);
        setShowThreadSkillPicker(false);
        clearSkill();
      }, 0);
    }
  }, [message.threadInfo, clearSkill]);

  useEffect(() => {
    if (threadReplyCount > 0) {
      setTimeout(() => {
        setIsThreadOpen(true);
      }, 0);
    }
  }, [threadReplyCount]);

  useEffect(() => {
    return () => {
      if (copiedTimeoutRef.current) {
        clearTimeout(copiedTimeoutRef.current);
      }
      if (feedbackAcknowledgementTimeoutRef.current) {
        clearTimeout(feedbackAcknowledgementTimeoutRef.current);
      }
    };
  }, []);


  // Focus and place cursor at end when edit mode first opens
  useEffect(() => {
    if (!isEditing || !editTextareaRef.current) return;
    const el = editTextareaRef.current;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
  }, [isEditing]);

  // Auto-resize textarea as content changes
  useEffect(() => {
    if (!isEditing || !editTextareaRef.current) return;
    const el = editTextareaRef.current;
    el.style.height = 'auto';
    el.style.height = `${el.scrollHeight}px`;
  }, [isEditing, editContent]);

  const handleEditSubmit = useCallback(() => {
    const trimmed = editContent.trim();
    if (!trimmed || trimmed === message.content) {
      setIsEditing(false);
      return;
    }
    onEdit?.(message.id, trimmed);
    setIsEditing(false);
  }, [editContent, message.content, message.id, onEdit]);

  // The menu is rendered through a portal (see render below) so it can escape
  // the message wrapper's `content-visibility: auto` paint containment in
  // MessageList, which otherwise clips anything positioned past the message's
  // own bounds — including this dropdown when the thread is collapsed.
  useLayoutEffect(() => {
    if (!showThreadMenu || !threadMenuButtonRef.current) {
      setThreadMenuPosition(null);
      return;
    }
    const rect = threadMenuButtonRef.current.getBoundingClientRect();
    setThreadMenuPosition({ top: rect.bottom + 4, left: rect.left });
  }, [showThreadMenu]);

  useEffect(() => {
    if (!showThreadMenu) {
      return;
    }
    const handleClickOutside = (event: MouseEvent) => {
      const target = event.target as Node;
      if (
        threadMenuButtonRef.current?.contains(target) ||
        threadMenuRef.current?.contains(target)
      ) {
        return;
      }
      setShowThreadMenu(false);
    };
    const handleDismiss = () => setShowThreadMenu(false);
    document.addEventListener('mousedown', handleClickOutside);
    window.addEventListener('scroll', handleDismiss, true);
    window.addEventListener('resize', handleDismiss);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      window.removeEventListener('scroll', handleDismiss, true);
      window.removeEventListener('resize', handleDismiss);
    };
  }, [showThreadMenu]);

  const scrollThreadRepliesToBottom = useCallback(() => {
    requestAnimationFrame(() => {
      if (!threadRepliesRef.current) {
        return;
      }
      threadRepliesRef.current.scrollTop = threadRepliesRef.current.scrollHeight;
    });
  }, []);

  // Auto-scroll thread replies with the same strategy as the main conversation:
  // new message -> scroll; streaming updates -> scroll; otherwise only when near bottom.
  useEffect(() => {
    if (!isThreadOpen) {
      return;
    }

    const replyCount = threadReplies.length;
    const hasNewReply = replyCount > prevThreadReplyCountRef.current;
    const lastReply = threadReplies[threadReplies.length - 1];
    const currentContent = lastReply?.content || '';
    const contentChanged = currentContent !== prevThreadContentRef.current;
    const isStreaming = lastReply?.isStreaming ?? false;
    const streamingJustFinished = prevThreadStreamingRef.current && !isStreaming;

    if (hasNewReply) {
      scrollThreadRepliesToBottom();
      shouldAutoScrollThreadRef.current = true;
    } else if (isStreaming && contentChanged) {
      scrollThreadRepliesToBottom();
      shouldAutoScrollThreadRef.current = true;
    } else if (streamingJustFinished) {
      scrollThreadRepliesToBottom();
      shouldAutoScrollThreadRef.current = true;
    } else if (shouldAutoScrollThreadRef.current && contentChanged) {
      scrollThreadRepliesToBottom();
    }

    prevThreadReplyCountRef.current = replyCount;
    prevThreadContentRef.current = currentContent;
    prevThreadStreamingRef.current = isStreaming;
  }, [isThreadOpen, threadReplies, scrollThreadRepliesToBottom]);

  // Ensure a thread opens at its latest reply.
  useEffect(() => {
    if (!isThreadOpen) {
      return;
    }
    scrollThreadRepliesToBottom();
    shouldAutoScrollThreadRef.current = true;
  }, [isThreadOpen, scrollThreadRepliesToBottom]);

  const bubbleClasses = isAssistant
    ? 'message-bubble message-bubble-assistant min-w-0 break-words leading-relaxed text-[#353740] dark:text-[#ececf1]'
    : 'message-bubble message-bubble-user inline-block min-w-0 break-words leading-relaxed rounded-2xl border border-[#2f6fd6]/10 bg-[#3574e0] px-4 py-3 text-white shadow-[0_1px_2px_rgba(21,60,132,0.18)] dark:border-white/[0.06] dark:bg-[#1e4fa3] dark:text-[#eef3ff] dark:shadow-[0_1px_3px_rgba(0,0,0,0.35)]';

  const markCopied = useCallback(() => {
    setCopied(true);
    if (copiedTimeoutRef.current) {
      clearTimeout(copiedTimeoutRef.current);
    }
    copiedTimeoutRef.current = setTimeout(() => {
      setCopied(false);
      copiedTimeoutRef.current = null;
    }, 2000);
  }, []);

  const copyToClipboard = async () => {
    try {
      if (hasGeneratedImage) {
        if ('ClipboardItem' in window && navigator.clipboard.write) {
          try {
            const adapterName =
              currentConversation?.adapterName ||
              (typeof window !== 'undefined' ? window.localStorage.getItem('chat-adapter-name') : null);
            const imageBlob = await getGeneratedImageBlob(message, adapterName);
            if (imageBlob) {
              const clipboardBlob = imageBlob.type === 'image/png' ? imageBlob : await convertBlobToPng(imageBlob);
              await navigator.clipboard.write([
                new ClipboardItem({ [clipboardBlob.type || 'image/png']: clipboardBlob }),
              ]);
              markCopied();
              return;
            }
          } catch (imageCopyError) {
            debugError('Failed to copy generated image, falling back to text:', imageCopyError);
          }
        }

        const fallbackText = getGeneratedImageFallbackText(message);
        if (fallbackText) {
          await navigator.clipboard.writeText(fallbackText);
          markCopied();
          return;
        }
        return;
      }

      await navigator.clipboard.writeText(message.content);
      markCopied();
    } catch (error) {
      debugError(hasGeneratedImage ? 'Failed to copy generated image:' : 'Failed to copy text:', error);
    }
  };

  const submitFeedback = useChatStore(state => state.submitFeedback);

  const flashFeedbackAcknowledgement = () => {
    setShowFeedbackAcknowledgement(true);
    if (feedbackAcknowledgementTimeoutRef.current) {
      clearTimeout(feedbackAcknowledgementTimeoutRef.current);
    }
    feedbackAcknowledgementTimeoutRef.current = setTimeout(() => {
      setShowFeedbackAcknowledgement(false);
      feedbackAcknowledgementTimeoutRef.current = null;
    }, 2000);
  };

  const handleFeedback = async (type: 'up' | 'down') => {
    if (!message.databaseMessageId || isFeedbackLoading) return;
    const willActivate = message.feedback !== type;
    // Opening the inline comment box replaces the "thanks" popover for thumbs-down.
    const openingCommentBox = type === 'down' && willActivate;
    setIsFeedbackLoading(true);
    try {
      const ok = await submitFeedback(message.id, type);
      if (!ok) return;
      if (openingCommentBox) {
        setShowFeedbackAcknowledgement(false);
        setShowFeedbackCommentBox(true);
      } else {
        setShowFeedbackCommentBox(false);
        if (willActivate) {
          flashFeedbackAcknowledgement();
        } else {
          setShowFeedbackAcknowledgement(false);
        }
      }
    } catch (error) {
      debugError('Failed to submit feedback:', error);
    } finally {
      setIsFeedbackLoading(false);
    }
  };

  const handleFeedbackCommentSubmit = async (comment: string) => {
    if (!message.databaseMessageId) return;
    setIsSubmittingFeedbackComment(true);
    try {
      const ok = await submitFeedback(message.id, 'down', comment);
      // On failure keep the box open so the user doesn't lose their text.
      if (!ok) return;
      setShowFeedbackCommentBox(false);
      flashFeedbackAcknowledgement();
    } catch (error) {
      debugError('Failed to submit feedback comment:', error);
    } finally {
      setIsSubmittingFeedbackComment(false);
    }
  };


  const handleThreadSubmit = async () => {
    if (!onSendThreadMessage || !message.threadInfo || threadLimitReached) {
      return;
    }
    const trimmed = threadInput.trim();
    if (!trimmed) {
      return;
    }
    const previousDraft = threadInput;
    const previousSkill = selectedSkill;
    const activeSkillName = selectedSkill?.name;
    setThreadInput('');
    setIsSendingThreadMessage(true);
    setShowThreadSkillPicker(false);
    clearThreadSuggestions();
    if (activeSkillName) {
      clearSkill();
    }
    try {
      await onSendThreadMessage(message.threadInfo.thread_id, message.id, trimmed, activeSkillName, threadSelectedModel ?? defaultModel ?? undefined, threadEffort.effort);
      // Refocus the thread input field after sending
      setTimeout(() => {
        if (threadTextareaRef.current) {
          threadTextareaRef.current.focus();
        }
      }, 100);
    } catch (error) {
      debugError('Failed to send thread message:', error);
      setThreadInput(previousDraft);
      if (previousSkill) {
        selectSkill(previousSkill);
      }
      // Refocus even on error so user can retry
      setTimeout(() => {
        if (threadTextareaRef.current) {
          threadTextareaRef.current.focus();
        }
      }, 100);
    } finally {
      setIsSendingThreadMessage(false);
    }
  };

  const selectThreadSkillAndClose = useCallback((skill: typeof skills[number]) => {
    selectSkill(skill);
    setShowThreadSkillPicker(false);
    setThreadInput(threadStashedDraftRef.current ?? '');
    threadStashedDraftRef.current = null;
    setActiveThreadSkillIndex(0);
    threadTextareaRef.current?.focus();
  }, [selectSkill]);

  const closeThreadSkillPicker = useCallback(() => {
    setShowThreadSkillPicker(false);
    setThreadInput(threadStashedDraftRef.current ?? '');
    threadStashedDraftRef.current = null;
    setActiveThreadSkillIndex(0);
    threadTextareaRef.current?.focus();
  }, []);

  // Opens the thread skill picker from the "/ Skills" hint — mirrors typing "/"
  // so the existing thread picker logic applies unchanged (and covers mobile).
  // Skill matching is anchored to the start of the input, so an existing reply
  // draft is stashed and restored once the picker closes.
  const openThreadSkillPicker = useCallback(() => {
    setThreadInput(prev => {
      threadStashedDraftRef.current = prev.length > 0 ? prev : null;
      return '/';
    });
    setShowThreadSkillPicker(true);
    setActiveThreadSkillIndex(0);
    threadTextareaRef.current?.focus();
  }, []);

  const handleThreadKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (showThreadSkillPicker) {
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        setActiveThreadSkillIndex(prev => {
          if (filteredThreadSkills.length === 0) {
            return 0;
          }
          return (prev + 1) % filteredThreadSkills.length;
        });
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        setActiveThreadSkillIndex(prev => {
          if (filteredThreadSkills.length === 0) {
            return 0;
          }
          return (prev - 1 + filteredThreadSkills.length) % filteredThreadSkills.length;
        });
        return;
      }
      if (event.key === 'Home') {
        event.preventDefault();
        setActiveThreadSkillIndex(0);
        return;
      }
      if (event.key === 'End') {
        event.preventDefault();
        setActiveThreadSkillIndex(Math.max(filteredThreadSkills.length - 1, 0));
        return;
      }
      if ((event.key === 'Enter' && !event.shiftKey) || event.key === 'Tab') {
        if (activeThreadSkill) {
          event.preventDefault();
          selectThreadSkillAndClose(activeThreadSkill);
          return;
        }
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        closeThreadSkillPicker();
        return;
      }
    }

    if (hasThreadSuggestions) {
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        selectNextThreadSuggestion();
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        selectPreviousThreadSuggestion();
        return;
      }
      if (event.key === 'Tab') {
        event.preventDefault();
        const targetIndex = threadSuggestionIndex >= 0 ? threadSuggestionIndex : 0;
        acceptThreadSuggestionByIndex(targetIndex);
        return;
      }
      if (event.key === 'ArrowRight' && isThreadCaretAtInputEnd()) {
        if (threadInlineSuggestion && activeThreadSuggestion) {
          event.preventDefault();
          handleSelectThreadSuggestion(activeThreadSuggestion.text);
          return;
        }
        if (threadSuggestionIndex >= 0) {
          event.preventDefault();
          acceptThreadSuggestionByIndex(threadSuggestionIndex);
          return;
        }
      }
      if (event.key === 'Enter' && threadSuggestionIndex >= 0) {
        event.preventDefault();
        acceptThreadSuggestionByIndex(threadSuggestionIndex);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        clearThreadSuggestions();
        return;
      }
    }

    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      handleThreadSubmit();
    }
  };

  const threadComposerDisabled =
    !message.threadInfo ||
    !onSendThreadMessage ||
    isThreadSendDisabled ||
    threadHasStreaming ||
    isSendingThreadMessage ||
    threadLimitReached;
  const showThreadSkillPlaceholderHint =
    !selectedSkill && skills.length > 0 && !threadComposerDisabled && threadInput.length === 0;
  const threadPlaceholderAttr = showThreadSkillPlaceholderHint
    ? threadPlaceholderWithHint
    : threadPlaceholder;
  const canClearThread =
    !!message.threadInfo &&
    !!onClearThread &&
    threadReplyCount > 0 &&
    !threadHasStreaming &&
    !isSendingThreadMessage &&
    !isThreadSendDisabled;

  const handleClearThread = async () => {
    if (!message.threadInfo || !onClearThread) {
      return;
    }

    setIsClearingThread(true);
    try {
      await onClearThread(message.id, message.threadInfo.thread_id);
      setShowClearThreadConfirmation(false);
      setIsThreadOpen(false);
      setThreadInput('');
    } catch (error) {
      debugError('Failed to clear thread:', error);
    } finally {
      setIsClearingThread(false);
    }
  };

  useEffect(() => {
    latestSelectedModelRef.current = selectedModel;
  }, [selectedModel]);

  useEffect(() => {
    setThreadSelectedModel(latestSelectedModelRef.current ?? defaultModel);
  }, [defaultModel]);

  useEffect(() => {
    if (!isThreadOpen || threadComposerDisabled) {
      prevIsSendingThreadMessageRef.current = isSendingThreadMessage;
      return;
    }
    const textarea = threadTextareaRef.current;
    if (!textarea) {
      prevIsSendingThreadMessageRef.current = isSendingThreadMessage;
      return;
    }

    const shouldFocusThreadComposer =
      pendingThreadFocusRef.current || prevIsSendingThreadMessageRef.current;

    if (!shouldFocusThreadComposer) {
      prevIsSendingThreadMessageRef.current = isSendingThreadMessage;
      return;
    }

    const frame = requestAnimationFrame(() => {
      // Keep scroll adjustment instant so caret appears right away.
      if (pendingThreadFocusRef.current) {
        threadComposerRef.current?.scrollIntoView({
          behavior: 'auto',
          block: 'nearest',
          inline: 'nearest'
        });
      }
      textarea.focus();
      const caretPos = textarea.value.length;
      textarea.setSelectionRange(caretPos, caretPos);
      pendingThreadFocusRef.current = false;
      prevIsSendingThreadMessageRef.current = isSendingThreadMessage;
    });

    return () => {
      cancelAnimationFrame(frame);
      prevIsSendingThreadMessageRef.current = isSendingThreadMessage;
    };
  }, [isThreadOpen, threadComposerDisabled, isSendingThreadMessage]);

  useEffect(() => {
    if (threadTextareaRef.current) {
      const maxHeight = 120;
      const textarea = threadTextareaRef.current;
      textarea.style.height = 'auto';
      const scrollHeight = textarea.scrollHeight;
      textarea.style.height = `${Math.min(scrollHeight, maxHeight)}px`;
      textarea.style.overflowY = scrollHeight > maxHeight ? 'auto' : 'hidden';
    }
  }, [threadInput]);

  const mainMessageContent = truncateLongContent(sanitizeMessageContent(message.content || ''));

  const renderedMessageContent = useMemo(() => {
    if (message.isStreaming && (!mainMessageContent || mainMessageContent === '…')) {
      return (
        <div className={mainMarkdownClassName}>
          <StreamingDots />
        </div>
      );
    }

    const streamingClass = message.isStreaming && isAssistant ? ' streaming-cursor' : '';

    return (
      <div className={streamingClass || undefined}>
        <MarkdownRenderer
          content={mainMessageContent}
          className={mainMarkdownClassName}
          syntaxTheme={syntaxTheme}
          isStreaming={Boolean(message.isStreaming) && isAssistant}
        />
      </div>
    );
  }, [mainMarkdownClassName, mainMessageContent, message.isStreaming, isAssistant, syntaxTheme]);

  const renderedThreadReplies = useMemo(() => {
    // Sort replies by timestamp to maintain chronological order
    // Show all messages in order, just like the main conversation
    const toMs = (ts: Date | string) => ts instanceof Date ? ts.getTime() : new Date(ts).getTime();
    const sortedReplies = [...threadReplies].sort((a, b) => toMs(a.timestamp) - toMs(b.timestamp));
    
    return sortedReplies.map((reply) => {
      const replyIsAssistant = reply.role === 'assistant';

      const replyMarkdownClass = replyIsAssistant ? threadAssistantMarkdownClass : threadUserMarkdownClass;
      const replyStreamingClass = reply.isStreaming && replyIsAssistant ? ' streaming-cursor' : '';
      const replyContent = reply.isStreaming && (!reply.content || reply.content === '…') ? (
        <div className={replyMarkdownClass}>
          <StreamingDots size="sm" />
        </div>
      ) : (
        <div className={replyStreamingClass || undefined}>
          <MarkdownRenderer
            content={truncateLongContent(sanitizeMessageContent(reply.content || ''))}
            className={replyMarkdownClass}
            syntaxTheme={syntaxTheme}
            isStreaming={Boolean(reply.isStreaming) && replyIsAssistant}
          />
        </div>
      );

      return (
        <div key={reply.id} className={`min-w-0 flex ${replyIsAssistant ? 'justify-start' : 'justify-end'}`}>
          <div className={replyIsAssistant ? 'min-w-0 w-full max-w-full' : 'min-w-0 max-w-[85%]'}>
            <div className={replyIsAssistant
              ? 'thread-markdown-wrapper overflow-x-visible text-sm rounded-2xl bg-white px-4 py-3 text-[#353740] shadow-sm dark:bg-[#1c1d21] dark:text-[#ececf1]'
              : 'thread-markdown-wrapper thread-markdown-wrapper-user overflow-x-visible text-sm rounded-2xl bg-[#3574e0] px-4 py-3 text-white dark:bg-[#1e4fa3]'
            }>
              {replyContent}
              {reply.audio && replyIsAssistant && !reply.isStreaming && (
                <AudioPlayer audio={reply.audio} audioFormat={reply.audioFormat} autoPlay={false} />
              )}
              {(reply.image || reply.imageUrl) && replyIsAssistant && !reply.isStreaming && (
                <ImageDisplay
                  image={reply.image}
                  imageUrl={reply.imageUrl}
                  imageFormat={reply.imageFormat}
                  revisedPrompt={reply.imageRevisedPrompt}
                />
              )}
              {(reply.video || reply.videoUrl) && replyIsAssistant && !reply.isStreaming && (
                <VideoDisplay
                  video={reply.video}
                  videoUrl={reply.videoUrl}
                  videoFormat={reply.videoFormat}
                  revisedPrompt={reply.videoRevisedPrompt}
                  adapterName={currentConversation?.adapterName}
                />
              )}
              {(reply.document || reply.documentUrl) && replyIsAssistant && !reply.isStreaming && (
                <DocumentDisplay
                  document={reply.document}
                  documentUrl={reply.documentUrl}
                  documentFormat={reply.documentFormat}
                  revisedPrompt={reply.documentRevisedPrompt}
                  adapterName={currentConversation?.adapterName}
                />
              )}
              {reply.generatedAudioUrl && replyIsAssistant && !reply.isStreaming && (
                <AudioPlayer
                  audioUrl={reply.generatedAudioUrl}
                  audioFormat={reply.generatedAudioFormat}
                  downloadFilename={`generated-audio.${reply.generatedAudioFormat || 'mp3'}`}
                  autoPlay={false}
                />
              )}
            </div>
            {replyIsAssistant && !reply.isStreaming && reply.content !== '' && reply.content !== t('chat.errors.servicePaused') && reply.model && (
              <div className="px-1 pt-0.5 text-[11px] text-gray-400 dark:text-[#9a9ab0]">
                {t('message.generatedBy', { model: reply.model })}
              </div>
            )}
            {replyIsAssistant && !reply.isStreaming && getEnableFeedbackButtons() && (
              <ThreadReplyFeedback reply={reply} />
            )}
          </div>
        </div>
      );
    });
  }, [currentConversation?.adapterName, syntaxTheme, t, threadAssistantMarkdownClass, threadReplies, threadUserMarkdownClass]);

  return (
    <div className="group animate-fadeIn min-w-0 w-full px-0">
      <div className="min-w-0 space-y-1">
        <div className={isAssistant ? undefined : 'flex flex-col items-end'}>
        <div className={bubbleClasses}>
          {isEditing ? (
            <div className="flex flex-col gap-2">
              <textarea
                ref={editTextareaRef}
                className="w-full resize-none overflow-hidden bg-transparent outline-none text-white placeholder-white/50 leading-relaxed"
                value={editContent}
                onChange={e => setEditContent(e.target.value)}
                onCompositionStart={() => setIsEditComposing(true)}
                onCompositionEnd={() => setIsEditComposing(false)}
                onKeyDown={e => {
                  if (e.key === 'Enter' && !e.shiftKey && !isEditComposing) {
                    e.preventDefault();
                    e.stopPropagation();
                    handleEditSubmit();
                  }
                  if (e.key === 'Escape') {
                    e.stopPropagation();
                    setIsEditing(false);
                    setEditContent(message.content || '');
                  }
                }}
                maxLength={AppConfig.maxMessageLength}
                rows={1}
                style={{ minHeight: '24px' }}
              />
              <div className="flex items-center justify-between gap-2 mt-1">
                <span className="text-xs text-white/60">{t('message.edit.willRegenerateHint')}</span>
                <div className="flex gap-2">
                  <button
                    onClick={() => {
                      setIsEditing(false);
                      setEditContent(message.content || '');
                    }}
                    className="px-3 py-1.5 text-xs font-medium rounded-full bg-white/15 text-white hover:bg-white/25 transition-colors"
                  >
                    {t('common.cancel')}
                  </button>
                  <button
                    onClick={handleEditSubmit}
                    className="px-3 py-1.5 text-xs font-medium rounded-full bg-white text-[#1e4fa3] hover:bg-white/90 transition-colors flex items-center gap-1.5"
                  >
                    <ArrowUp className="w-3.5 h-3.5" />
                    {t('common.send')}
                  </button>
                </div>
              </div>
            </div>
          ) : (
            renderedMessageContent
          )}

          {message.attachments && message.attachments.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-2">
              {message.attachments.map(file => (
                <FileChip
                  key={file.file_id}
                  filename={file.filename}
                  fileId={file.file_id}
                  status="completed"
                  statusText={`${(file.file_size / 1024).toFixed(1)} KB`}
                />
              ))}
            </div>
          )}

          {message.audio && isAssistant && !message.isStreaming && (
            <AudioPlayer audio={message.audio} audioFormat={message.audioFormat} autoPlay={false} />
          )}

          {(message.image || message.imageUrl) && isAssistant && !message.isStreaming && (
            <ImageDisplay
              image={message.image}
              imageUrl={message.imageUrl}
              imageFormat={message.imageFormat}
              revisedPrompt={message.imageRevisedPrompt}
            />
          )}

          {(message.video || message.videoUrl) && isAssistant && !message.isStreaming && (
            <VideoDisplay
              video={message.video}
              videoUrl={message.videoUrl}
              videoFormat={message.videoFormat}
              revisedPrompt={message.videoRevisedPrompt}
              adapterName={currentConversation?.adapterName}
            />
          )}

          {(message.document || message.documentUrl) && isAssistant && !message.isStreaming && (
            <DocumentDisplay
              document={message.document}
              documentUrl={message.documentUrl}
              documentFormat={message.documentFormat}
              revisedPrompt={message.documentRevisedPrompt}
              adapterName={currentConversation?.adapterName}
            />
          )}

          {message.generatedAudioUrl && isAssistant && !message.isStreaming && (
            <AudioPlayer
              audioUrl={message.generatedAudioUrl}
              audioFormat={message.generatedAudioFormat}
              downloadFilename={`generated-audio.${message.generatedAudioFormat || 'mp3'}`}
              autoPlay={false}
            />
          )}
        </div>

        {!isAssistant && !isEditing && (
          <div className="flex items-center gap-0.5 py-1 text-gray-400 dark:text-[#8e8ea0]">
            <button
              onClick={copyToClipboard}
              className="rounded-md p-1.5 transition-colors hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]"
              title={copyLabel}
              aria-label={copyLabel}
            >
              {copied
                ? <Check className="h-4 w-4 text-emerald-500 dark:text-emerald-400" />
                : <Copy className="h-4 w-4" />
              }
            </button>
            {onEdit && (
              <button
                onClick={() => {
                  setEditContent(message.content || '');
                  setIsEditing(true);
                }}
                className="rounded-md p-1.5 transition-colors hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]"
                title={t('message.editAriaLabel')}
                aria-label={t('message.editAriaLabel')}
              >
                <Edit2 className="h-4 w-4" />
              </button>
            )}
          </div>
        )}
        </div>

        {isAssistant && !message.isStreaming && message.content !== '' && message.content !== t('chat.errors.servicePaused') && message.model && (
          <div className="px-1 pt-0.5 text-[11px] text-gray-400 dark:text-[#9a9ab0]">
            {t('message.generatedBy', { model: message.model })}
          </div>
        )}

        {isAssistant && !message.isStreaming && (
          <div className="py-1 flex flex-nowrap items-center gap-0.5 text-gray-400 dark:text-[#8e8ea0] transition-opacity">
              {/* Copy */}
              {!hasGeneratedVideo && (
                <button
                  onClick={copyToClipboard}
                  className="rounded-md p-1.5 transition-colors hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]"
                  title={copyLabel}
                  aria-label={copyLabel}
                >
                  {copied
                    ? <Check className="h-4 w-4 text-emerald-500 dark:text-emerald-400" />
                    : <Copy className="h-4 w-4" />
                  }
                </button>
              )}

              {/* Feedback */}
              {showFullAssistantActions && getEnableFeedbackButtons() && (
                <div className="relative flex items-center gap-0.5">
                  <button
                    onClick={() => handleFeedback('up')}
                    disabled={isFeedbackLoading || !message.databaseMessageId}
                    className={`rounded-md p-1.5 transition-colors ${isFeedbackLoading || !message.databaseMessageId ? 'opacity-50 cursor-not-allowed' : ''} ${message.feedback === 'up' ? 'text-green-600 dark:text-green-400' : 'hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]'}`}
                    title={t('message.feedback.good')}
                    aria-label={t('message.feedback.good')}
                  >
                    <ThumbsUp className="h-4 w-4" />
                  </button>
                  <button
                    onClick={() => handleFeedback('down')}
                    disabled={isFeedbackLoading || !message.databaseMessageId}
                    className={`rounded-md p-1.5 transition-colors ${isFeedbackLoading || !message.databaseMessageId ? 'opacity-50 cursor-not-allowed' : ''} ${message.feedback === 'down' ? 'text-red-600 dark:text-red-400' : 'hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]'}`}
                    title={t('message.feedback.poor')}
                    aria-label={t('message.feedback.poor')}
                  >
                    <ThumbsDown className="h-4 w-4" />
                  </button>
                  {showFeedbackAcknowledgement && <FeedbackThanks />}
                </div>
              )}

              {/* Add/edit feedback comment (thumbs-down only) */}
              {showFullAssistantActions && getEnableFeedbackButtons() && message.feedback === 'down' && !showFeedbackCommentBox && (
                <button
                  type="button"
                  onClick={() => setShowFeedbackCommentBox(true)}
                  className="inline-flex items-center rounded-md px-2 py-1 text-xs font-medium transition-colors hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]"
                >
                  {message.feedbackComment
                    ? t('message.feedback.commentEdit')
                    : t('message.feedback.commentPrompt')}
                </button>
              )}

              {/* Regenerate */}
              {showFullAssistantActions && onRegenerate && (
                <button
                  onClick={() => onRegenerate(message.id)}
                  className="rounded-md p-1.5 transition-colors hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]"
                  title={t('message.regenerateTitle')}
                  aria-label={t('message.regenerateAriaLabel')}
                >
                  <RotateCcw className="h-4 w-4" />
                </button>
              )}

              {/* Reply in thread */}
              {showFullAssistantActions && threadsEnabled && message.supportsThreading && !message.threadInfo && onStartThread && sessionId && (
                <button
                  type="button"
                  onClick={() => {
                    pendingThreadFocusRef.current = true;
                    setIsThreadOpen(true);
                    onStartThread(message.id, sessionId);
                  }}
                  className="ml-1 inline-flex items-center gap-1.5 rounded-full border border-blue-200 bg-blue-50 px-2.5 py-1.5 text-xs text-blue-700 shadow-sm transition-all hover:border-blue-300 hover:bg-blue-100 hover:text-blue-800 hover:shadow-md dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-200 dark:hover:border-blue-400/50 dark:hover:bg-blue-500/20 dark:hover:text-blue-100 animate-follow-up-enter whitespace-nowrap"
                  title={t('message.thread.continueDiscussionTitle')}
                  aria-label={t('message.thread.continueDiscussionAriaLabel')}
                >
                  <CornerDownRight className="h-3.5 w-3.5 shrink-0" />
                  <span>{t('message.thread.continueLabel')}</span>
                </button>
              )}
          </div>
        )}

        {/* Thread entry point once a thread exists: a single toggle that owns
            open/closed state, with the rare "clear" action tucked behind an
            overflow menu so it never competes with the everyday toggle. */}
        {threadsEnabled && message.threadInfo && (
          <div className="mt-1.5 flex items-center gap-1">
            <button
              type="button"
              onClick={() => setIsThreadOpen(prev => !prev)}
              aria-expanded={isThreadOpen}
              className={`inline-flex min-w-0 items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium transition-colors ${
                isThreadOpen
                  ? 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-200'
                  : 'border-gray-200 bg-transparent text-gray-600 hover:bg-gray-100 hover:text-gray-800 dark:border-[#3c3f4a] dark:text-[#bfc2cd] dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]'
              }`}
            >
              <CornerDownRight className="h-3.5 w-3.5 shrink-0" />
              <span className="truncate">{t('message.thread.replyCount', { count: threadReplyCount })}</span>
              {isThreadOpen
                ? <ChevronUp className="h-3 w-3 shrink-0" />
                : <ChevronDown className="h-3 w-3 shrink-0" />
              }
            </button>
            {canClearThread && (
              <>
                <button
                  type="button"
                  ref={threadMenuButtonRef}
                  onClick={() => setShowThreadMenu(prev => !prev)}
                  className="inline-flex items-center rounded-full p-1.5 text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700 dark:text-[#8e8ea0] dark:hover:bg-[#3c3f4a] dark:hover:text-[#ececf1]"
                  title={t('message.thread.optionsTitle')}
                  aria-label={t('message.thread.optionsTitle')}
                  aria-haspopup="menu"
                  aria-expanded={showThreadMenu}
                >
                  <MoreHorizontal className="h-4 w-4" />
                </button>
                {showThreadMenu && threadMenuPosition && typeof document !== 'undefined' && createPortal(
                  <div
                    ref={threadMenuRef}
                    role="menu"
                    style={{ top: threadMenuPosition.top, left: threadMenuPosition.left }}
                    className="fixed z-50 w-40 overflow-hidden rounded-lg border border-gray-200 bg-white py-1 shadow-lg dark:border-[#3b3c49] dark:bg-[#202123]"
                  >
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => {
                        setShowThreadMenu(false);
                        setShowClearThreadConfirmation(true);
                      }}
                      className="block w-full px-3 py-1.5 text-left text-xs font-medium text-red-600 transition-colors hover:bg-red-50 dark:text-red-300 dark:hover:bg-red-900/30"
                    >
                      {t('message.thread.clearTitle')}
                    </button>
                  </div>,
                  document.body
                )}
              </>
            )}
          </div>
        )}

        {isAssistant && !message.isStreaming && showFullAssistantActions && getEnableFeedbackButtons() &&
          message.feedback === 'down' && showFeedbackCommentBox && (
          <FeedbackCommentBox
            initialValue={message.feedbackComment}
            onSubmit={handleFeedbackCommentSubmit}
            onCancel={() => setShowFeedbackCommentBox(false)}
            isSubmitting={isSubmittingFeedbackComment}
          />
        )}

        {threadsEnabled && message.threadInfo && isThreadOpen && (
          <div className="thread-panel mt-2 rounded-2xl border border-gray-200/80 bg-gray-50/70 p-3 sm:p-4 dark:border-white/10 dark:bg-white/[0.03]">
                {/* A self-contained floating chip, pinned to the top of the
                    viewport while scrolling through a long thread, so
                    collapsing it never requires scrolling back up to the
                    parent message's own toggle. Kept as an inset pill (its
                    own background/border/shadow) rather than a flush header
                    bar, so it reads clearly over the card in both themes
                    instead of clipping into the card's rounded corners. */}
                <div className="sticky top-2 z-10 mb-2 flex justify-end">
                  <button
                    type="button"
                    onClick={() => setIsThreadOpen(false)}
                    className="inline-flex items-center gap-1 rounded-full border border-gray-200 bg-white px-2.5 py-1 text-xs font-medium text-gray-600 shadow-md transition-colors hover:border-gray-300 hover:bg-gray-50 hover:text-gray-900 dark:border-white/10 dark:bg-[#2a2a2a] dark:text-[#d4d4dc] dark:hover:bg-[#333438] dark:hover:text-white"
                    aria-label={t('message.thread.collapseAriaLabel')}
                    title={t('message.thread.collapseAriaLabel')}
                  >
                    <ChevronUp className="h-3.5 w-3.5" />
                    <span>{t('message.thread.collapseLabel')}</span>
                  </button>
                </div>
                <div
                  ref={threadRepliesRef}
                  className="thread-replies-scroll space-y-3 pb-1"
                  onScroll={() => {
                    if (!threadRepliesRef.current) return;
                    const { scrollTop, scrollHeight, clientHeight } = threadRepliesRef.current;
                    shouldAutoScrollThreadRef.current = scrollHeight - scrollTop - clientHeight < 100;
                  }}
                >
                  {threadReplyCount > 0 ? renderedThreadReplies : null}
                </div>

                {threadLimitMessage && (
                  <div className="mt-3 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-500/30 dark:bg-[#2f2410] dark:text-amber-100">
                    {threadLimitMessage}
                    {isGuest && (
                      <div className="mt-2">
                        <button
                          type="button"
                          onClick={() => useLoginPromptStore.getState().openLoginPrompt(t('message.thread.signInPromptMessage'))}
                          className="inline-flex items-center gap-1 rounded-md bg-blue-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-blue-700 dark:bg-blue-500 dark:hover:bg-blue-600"
                        >
                          {t('message.thread.signInForHigherLimits')}
                        </button>
                      </div>
                    )}
                  </div>
                )}

                <div
                  ref={threadComposerRef}
                  className="mt-1 w-full max-w-[64rem] bg-transparent pt-1"
                >
                  <div className="flex items-center gap-2 rounded-xl border border-gray-200 bg-white px-3 py-2 shadow-sm dark:border-[#242424] dark:bg-[#141414]">
                    {selectedSkill && (
                      <div className="flex h-8 shrink-0 items-center gap-1.5 self-center rounded-full border border-gray-300 bg-white px-2.5 text-xs text-gray-700 shadow-sm dark:border-[#3a3a3a] dark:bg-[#1a1a1a] dark:text-gray-200">
                        <span className="min-w-0 truncate font-medium capitalize">
                          {selectedSkill.name.replace(/-/g, ' ')}
                        </span>
                        <button
                          type="button"
                          onClick={() => clearSkill()}
                          className="-mr-1 flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-white/10 dark:hover:text-gray-100"
                          aria-label={t('message.thread.removeSkillAriaLabel')}
                        >
                          <X className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                      </div>
                    )}
                    {/* Mobile only, mirroring the main composer: on desktop the
                        placeholder teaches the shortcut, so the button would
                        repeat it on the same line. */}
                    {!selectedSkill && skills.length > 0 && !threadComposerDisabled && (
                      <button
                        type="button"
                        onClick={openThreadSkillPicker}
                        className="flex h-8 shrink-0 items-center gap-1.5 self-center rounded-full border border-gray-300 bg-white px-2.5 text-xs font-medium text-gray-600 shadow-sm transition-colors hover:bg-gray-100 hover:text-gray-900 focus:outline-none focus-visible:ring-2 focus-visible:ring-gray-300 dark:border-[#3a3a3a] dark:bg-[#1a1a1a] dark:text-gray-300 dark:hover:bg-white/10 dark:hover:text-gray-100 dark:focus-visible:ring-gray-600 md:hidden"
                        aria-label={t('message.thread.skillsHintAriaLabel')}
                        title={t('message.thread.skillsHint')}
                      >
                        <KeyCap>/</KeyCap>
                        <span className="sr-only">{t('messageInput.skillsHint.keyLabel')}</span>
                        {t('messageInput.skillsHint.text')}
                      </button>
                    )}
                    <div className="relative flex min-h-8 flex-1 items-center min-w-0">
                      <label htmlFor={threadInputId} className="sr-only">
                        {t('message.thread.placeholder')}
                      </label>
                      {(threadSkillInlineSuggestion || threadInlineSuggestion) && (
                        <div
                          className="pointer-events-none absolute inset-0 whitespace-pre-wrap px-0 py-0 text-base leading-8 text-gray-400 dark:text-[#8e8ea0] sm:text-sm sm:leading-8"
                          aria-hidden="true"
                        >
                          <span className="invisible">{threadInput}</span>
                          <span>{threadSkillInlineSuggestion ?? threadInlineSuggestion}</span>
                        </div>
                      )}
                      {/* The native placeholder goes transparent so this overlay
                          can render the "/" as a real keycap. The hint carries no
                          colour of its own — it inherits the placeholder tone so
                          the line reads as one piece of text in both themes. */}
                      {showThreadSkillPlaceholderHint && (
                        <div
                          className="pointer-events-none absolute inset-0 truncate whitespace-nowrap px-0 py-0 text-base leading-8 text-slate-500 dark:text-[#70707c] sm:text-sm sm:leading-8"
                          aria-hidden="true"
                        >
                          {threadPlaceholder}
                          <span className="ml-1 hidden md:inline">
                            {threadSkillHintBefore} <KeyCap className="mx-0.5">/</KeyCap> {threadSkillHintAfter}
                          </span>
                        </div>
                      )}
                      <textarea
                        id={threadInputId}
                        ref={threadTextareaRef}
                        className={`relative z-10 block h-8 w-full min-w-0 resize-none overflow-hidden bg-transparent px-0 py-0 text-base leading-8 text-[#353740] outline-none transition focus:outline-none disabled:opacity-60 dark:text-[#ececf1] sm:text-sm sm:leading-8 ${
                          showThreadSkillPlaceholderHint
                            ? 'placeholder-transparent dark:placeholder-transparent'
                            : 'placeholder-slate-500 dark:placeholder-[#70707c]'
                        }`}
                        placeholder={threadPlaceholderAttr}
                        aria-label={t('message.thread.placeholder')}
                        value={threadInput}
                        onChange={e => {
                          const value = e.target.value;
                          if (value.startsWith('/')) {
                            setThreadInput(value);
                            setActiveThreadSkillIndex(0);
                            setShowThreadSkillPicker(true);
                            clearThreadSuggestions();
                            return;
                          }
                          if (value.length === 0 && threadStashedDraftRef.current !== null) {
                            // Deleting the "/" back to an empty composer dismisses
                            // the picker, so treat it like Escape and hand the
                            // reply draft back rather than dropping it.
                            setThreadInput(threadStashedDraftRef.current);
                            threadStashedDraftRef.current = null;
                            setShowThreadSkillPicker(false);
                            return;
                          }
                          // Typing past the leading "/" turns this back into a
                          // normal draft — drop the stash so it can't reappear.
                          threadStashedDraftRef.current = null;
                          setThreadInput(value);
                          setShowThreadSkillPicker(false);
                        }}
                        onKeyDown={handleThreadKeyDown}
                        disabled={threadComposerDisabled}
                        rows={1}
                        maxLength={threadCharLimit}
                        style={{
                          minHeight: '32px',
                          maxHeight: '120px',
                          outline: 'none',
                          boxShadow: 'none',
                          WebkitAppearance: 'none',
                          MozAppearance: 'none',
                          appearance: 'none'
                        }}
                      />
                    </div>
                    <div className="flex items-center justify-between sm:justify-end gap-2">
                      <ModelPickerButton
                        availableModels={threadModelOptions}
                        defaultModel={defaultModel}
                        selectedModel={threadSelectedModel}
                        onSelect={setThreadSelectedModel}
                        maxWidthClass="max-w-[120px]"
                        triggerPaddingClass="px-2 py-1"
                        staticPaddingClass="px-2 py-1"
                        triggerTitle={t('message.thread.selectModelTitle')}
                        listboxLabel={t('message.thread.selectModelTitle')}
                      />
                      <EffortPickerButton selection={threadEffort} />
                      {threadInput.trim().length > 0 && (
                        <button
                          type="button"
                          onClick={handleThreadSubmit}
                          disabled={threadComposerDisabled || threadInput.trim().length === 0}
                          className="flex h-10 w-10 sm:h-8 sm:w-8 items-center justify-center rounded-full transition active:scale-95 bg-blue-600 text-white hover:bg-blue-700 dark:bg-blue-500 dark:hover:bg-blue-400 disabled:cursor-not-allowed"
                          title={t('message.thread.sendMessageTitle')}
                        >
                          <ArrowUp className="h-5 w-5 sm:h-4 sm:w-4" />
                        </button>
                      )}
                    </div>
                  </div>
                  {showThreadSkillPicker && (
                    <div className="w-full pt-1">
                      <SkillPicker
                        skills={skills}
                        isLoading={skillsLoading}
                        selectedSkill={selectedSkill}
                        activeSkillName={activeThreadSkill?.name}
                        query={threadSkillQuery}
                        onActiveSkillChange={(skill) => {
                          const nextIndex = filteredThreadSkills.findIndex(item => item.name === skill.name);
                          if (nextIndex >= 0) {
                            setActiveThreadSkillIndex(nextIndex);
                          }
                        }}
                        onSelect={selectThreadSkillAndClose}
                        onClose={closeThreadSkillPicker}
                      />
                    </div>
                  )}
                  {showThreadAutocompletePanel && (
                    <div role="listbox" aria-label={t('messageInput.autocompletePanel.ariaLabel')} className="w-full pt-1">
                      {threadSuggestions.map((suggestion, index) => {
                        const isSelected = index === threadSuggestionIndex;
                        return (
                          <button
                            key={index}
                            type="button"
                            role="option"
                            aria-selected={isSelected}
                            className={`flex w-full items-center gap-3 px-3 py-3 md:py-2.5 text-left text-[15px] md:text-sm transition-colors ${
                              isSelected
                                ? 'bg-gray-100 dark:bg-[#2d2f39]'
                                : 'hover:bg-gray-50 dark:hover:bg-[#2d2f39]/60'
                            }`}
                            onClick={() => handleSelectThreadSuggestion(suggestion.text)}
                            onMouseEnter={() => setThreadSuggestionIndex(index)}
                          >
                            {renderThreadSuggestionText(suggestion.text)}
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>

          </div>
        )}
      </div>
      <ConfirmationModal
        isOpen={showClearThreadConfirmation}
        onClose={() => {
          if (!isClearingThread) {
            setShowClearThreadConfirmation(false);
          }
        }}
        onConfirm={handleClearThread}
        title={t('message.confirmation.clearRepliesTitle')}
        message={t('message.confirmation.clearRepliesMessage')}
        confirmText={t('common.clear')}
        cancelText={t('common.cancel')}
        type="danger"
        isLoading={isClearingThread}
      />
    </div>
  );
}
