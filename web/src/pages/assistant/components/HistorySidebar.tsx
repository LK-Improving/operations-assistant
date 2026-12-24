import React, { useMemo } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { formatSessionTimestamp, groupSessionsByRecency } from '@/services/sessions';
import type { ChatSession } from '@/types/uiBlocks';

interface Props {
  sessions: ChatSession[];
  activeSessionId: string;
  disabled?: boolean;
  onSelect: (id: string) => void;
  onNewChat: () => void;
  onDelete: (id: string) => void;
}

export const HistorySidebar: React.FC<Props> = ({
  sessions,
  activeSessionId,
  disabled,
  onSelect,
  onNewChat,
  onDelete,
}) => {
  const groups = useMemo(() => groupSessionsByRecency(sessions), [sessions]);

  return (
    <section
      id="history-panel"
      aria-label="会话历史"
      style={{ width: '220px', minWidth: '220px' }}
      className="h-full bg-surface border border-border-subtle rounded-md shadow-sm p-md flex flex-col gap-md shrink-0 overflow-hidden"
    >
      {/* 细节修复 #2：左侧「+ 新对话」补 1px 清晰边框 */}
      <button
        id="btn-new-chat"
        type="button"
        disabled={disabled}
        onClick={onNewChat}
        className="w-full inline-flex items-center justify-center gap-sm px-md py-sm rounded bg-surface text-on-surface border border-[#D1D5DB] shadow-[0_1px_2px_rgba(18,49,40,0.04)] hover:bg-surface-subtle hover:border-[#BFC6CC] disabled:opacity-55 transition-colors duration-state-change whitespace-nowrap focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/30"
      >
        <Plus className="w-[15px] h-[15px] text-on-surface-muted" aria-hidden="true" />
        <span className="font-label text-label-lg">新对话</span>
      </button>

      {/* 按时间分组的历史会话 */}
      <div className="flex-1 min-h-0 flex flex-col gap-lg overflow-y-auto pr-[2px]">
        {groups.map((group) => (
          <div key={group.label} className="flex flex-col gap-xs">
            <div className="font-label text-label-sm text-on-surface-muted px-sm">
              {group.label}
            </div>
            {group.items.map((session) => {
              const active = session.id === activeSessionId;
              const timeLabel = formatSessionTimestamp(session.updatedAt);
              return (
                <div
                  key={session.id}
                  className={`group relative rounded transition-colors duration-state-change ${
                    active
                      ? 'bg-primary-container text-on-primary-container'
                      : 'bg-surface hover:bg-surface-subtle text-on-surface'
                  }`}
                >
                  <button
                    type="button"
                    disabled={disabled && !active}
                    onClick={() => onSelect(session.id)}
                    className="w-full text-left px-md py-sm pr-8 rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/30"
                  >
                    <div
                      className={`truncate ${
                        active ? 'font-label text-label-lg' : 'font-body text-body-sm text-on-surface'
                      }`}
                    >
                      {session.title}
                    </div>
                    <div className="font-label text-label-sm text-on-surface-muted mt-xs truncate">
                      {timeLabel} · {session.subtitle}
                    </div>
                  </button>

                  {sessions.length > 1 ? (
                    <button
                      type="button"
                      aria-label={`删除会话 ${session.title}`}
                      disabled={disabled}
                      onClick={(event) => {
                        event.stopPropagation();
                        onDelete(session.id);
                      }}
                      className="opacity-0 group-hover:opacity-100 focus:opacity-100 absolute right-1.5 top-2 p-1 rounded text-on-surface-muted hover:text-error hover:bg-surface/80 transition-opacity duration-state-change"
                    >
                      <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                    </button>
                  ) : null}
                </div>
              );
            })}
          </div>
        ))}
      </div>
    </section>
  );
};
