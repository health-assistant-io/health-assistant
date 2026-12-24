import React, { useState, useRef, useEffect } from 'react';
import { useParams } from 'react-router-dom';
import { useNavigate } from 'react-router-dom';
import { SegmentedTabs } from '@neuronection/assistant-ui';
import { AIChatInterface, type AIChatHandlers } from '../../components/layout/AIChatInterface';
import { PageHeader } from '../../components/ui/PageHeader';
import { StickyToolbar } from '../../components/ui/StickyToolbar';
import { SessionList } from '../../components/chat/SessionList';
import { HealthChatProvider, useHealthChatContext } from '../../components/chat/useHealthChat';
import { HealthPersonaSwitcher } from '../../components/chat/persona/HealthPersonaSwitcher';
import {
  Sparkles,
  MessageSquare,
  BarChart2,
  History,
  Plus,
  Database,
  Minimize2,
  Wrench,
  MoreHorizontal,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useUIStore } from '../../store/slices/uiSlice';
import { ActiveTaskBadge } from '../../components/ui/ActiveTaskBadge';

type AITab = 'chat' | 'insights' | 'actions';

const AIChatPage: React.FC = () => {
  const { sessionId } = useParams<{ sessionId: string }>();
  const [activeTab, setActiveTab] = useState<AITab>('chat');
  const interfaceRef = useRef<AIChatHandlers>(null);

  return (
    <HealthChatProvider
      isFullScreen={true}
      initialSessionId={sessionId}
      getContext={() => ({ current_tab: activeTab })}
    >
      <AIChatPageContent
        sessionId={sessionId}
        activeTab={activeTab}
        setActiveTab={setActiveTab}
        interfaceRef={interfaceRef}
      />
    </HealthChatProvider>
  );
};

interface AIChatPageContentProps {
  sessionId?: string;
  activeTab: AITab;
  setActiveTab: (tab: AITab) => void;
  interfaceRef: React.RefObject<AIChatHandlers>;
}

const AIChatPageContent: React.FC<AIChatPageContentProps> = ({
  sessionId,
  activeTab,
  setActiveTab,
  interfaceRef,
}) => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const chat = useHealthChatContext();
  const lastNonAiPath = useUIStore((state) => state.lastNonAiPath);
  const setAIDrawerOpen = useUIStore((state) => state.setAIDrawerOpen);
  const [isMoreOpen, setIsMoreOpen] = useState(false);
  const moreRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!isMoreOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (moreRef.current && !moreRef.current.contains(event.target as Node)) {
        setIsMoreOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setIsMoreOpen(false);
    };
    document.addEventListener('mousedown', onPointerDown);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [isMoreOpen]);

  const tabItems = [
    { value: 'chat', icon: MessageSquare, label: t('ai_chat.tabs.chat') },
    { value: 'insights', icon: BarChart2, label: t('ai_chat.tabs.insights') },
    { value: 'actions', icon: Sparkles, label: t('ai_chat.tabs.actions') },
  ];

  const closeMore = () => setIsMoreOpen(false);
  const activeTabLabel =
    tabItems.find((item) => item.value === activeTab)?.label ?? t('ai_chat.tabs.chat');

  return (
    <div className="flex-1 flex flex-col bg-white dark:bg-dark-bg animate-in fade-in duration-300 overflow-hidden min-h-0">
      <PageHeader
        title={t('ai_chat.header.title')}
        subtitle={t('ai_chat.header.subtitle')}
        icon={<Sparkles className="w-8 h-8 text-indigo-500" aria-hidden="true" />}
        breadcrumbs={[]}
        showBackButton={true}
      />

      <StickyToolbar
        className="px-4 md:px-6 pt-4 mb-2"
        details={<HealthPersonaSwitcher surface="page" />}
        center={
          <SegmentedTabs
            className="bg-gray-100 dark:bg-dark-surface/50"
            items={tabItems}
            value={activeTab}
            onValueChange={(value) => setActiveTab(value as AITab)}
            ariaLabel={t('ai_chat.tabs.label')}
            wrap
          />
        }
        actions={
          <div className="flex items-center gap-1 sm:gap-2">
            <ActiveTaskBadge taskType="chat" className="mr-1 sm:mr-3" />
            <button
              type="button"
              onClick={() => interfaceRef.current?.toggleHistory()}
              className="lg:hidden p-2.5 text-gray-500 hover:text-indigo-600 dark:text-dark-muted dark:hover:text-dark-text rounded-xl hover:bg-indigo-50 dark:hover:bg-dark-surface transition-all"
              title={t('ai_chat.tooltips.history')}
              aria-label={t('ai_chat.tooltips.history')}
              aria-haspopup="dialog"
              aria-expanded={chat.isHistoryOpen}
              aria-controls="ai-chat-history-sheet"
            >
              <History className="w-5 h-5" aria-hidden="true" />
            </button>
            <button
              type="button"
              onClick={() => interfaceRef.current?.startNewChat()}
              className="lg:hidden p-2.5 text-gray-500 hover:text-indigo-600 dark:text-dark-muted dark:hover:text-dark-text rounded-xl hover:bg-indigo-50 dark:hover:bg-dark-surface transition-all"
              title={t('ai_chat.tooltips.new_chat')}
              aria-label={t('ai_chat.tooltips.new_chat')}
            >
              <Plus className="w-5 h-5" aria-hidden="true" />
            </button>
            <div className="relative" ref={moreRef}>
              <button
                type="button"
                onClick={() => setIsMoreOpen((open) => !open)}
                className="p-2.5 text-gray-500 hover:text-indigo-600 dark:text-dark-muted dark:hover:text-dark-text rounded-xl hover:bg-indigo-50 dark:hover:bg-dark-surface transition-all"
                title={t('ai_chat.more')}
                aria-label={t('ai_chat.more')}
                aria-haspopup="menu"
                aria-expanded={isMoreOpen}
                aria-controls="ai-chat-more-menu"
              >
                <MoreHorizontal className="w-5 h-5" aria-hidden="true" />
              </button>
              {isMoreOpen && (
                <div
                  id="ai-chat-more-menu"
                  role="menu"
                  aria-label={t('ai_chat.more')}
                  className="absolute right-0 mt-2 w-56 z-1050 bg-white dark:bg-dark-surface border border-gray-100 dark:border-dark-border rounded-2xl shadow-xl py-2"
                >
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      closeMore();
                      interfaceRef.current?.toggleToolsModal();
                    }}
                    className="w-full flex items-center gap-3 px-4 py-2.5 hover:bg-indigo-50 dark:hover:bg-indigo-900/20 text-gray-700 dark:text-dark-text transition-colors text-left"
                  >
                    <Wrench className="w-4 h-4 text-indigo-500" aria-hidden="true" />
                    <span className="text-xs font-bold">{t('ai_chat.tooltips.agent_capabilities')}</span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      closeMore();
                      interfaceRef.current?.toggleLedger();
                    }}
                    className="w-full flex items-center gap-3 px-4 py-2.5 hover:bg-indigo-50 dark:hover:bg-indigo-900/20 text-gray-700 dark:text-dark-text transition-colors text-left"
                  >
                    <Database className="w-4 h-4 text-indigo-500" aria-hidden="true" />
                    <span className="text-xs font-bold">{t('ai_chat.tooltips.ledger')}</span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      closeMore();
                      setAIDrawerOpen(true);
                      navigate(lastNonAiPath || '/');
                    }}
                    className="w-full flex items-center gap-3 px-4 py-2.5 hover:bg-indigo-50 dark:hover:bg-indigo-900/20 text-gray-700 dark:text-dark-text transition-colors text-left"
                  >
                    <Minimize2 className="w-4 h-4 text-indigo-500" aria-hidden="true" />
                    <span className="text-xs font-bold">{t('ai_chat.tooltips.minimize')}</span>
                  </button>
                </div>
              )}
            </div>
          </div>
        }
      />
      <div
        id="ai-chat-tabpanel"
        role="tabpanel"
        aria-label={activeTabLabel}
        className="flex-1 flex min-h-0"
      >
        <aside className="hidden lg:flex w-72 shrink-0 flex-col border-r border-gray-100 dark:border-dark-border p-2 min-h-0">
          <SessionList />
        </aside>
        <div className="flex-1 relative flex flex-col min-h-0 min-w-0">
          <AIChatInterface
            isFullScreen={true}
            initialSessionId={sessionId}
            hideHeader={true}
            activeTab={activeTab}
            onTabChange={setActiveTab}
            interfaceRef={interfaceRef}
          />
        </div>
      </div>
    </div>
  );
};

export default AIChatPage;
