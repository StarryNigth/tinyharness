import { useEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import rehypeHighlight from 'rehype-highlight';
import logoUrl from '../assets/logo.svg';
import { useApp } from '../store';
import { argsSummary, buildChatItems, formatArgs, formatDuration, type ChatItem } from '../lib/chat';
import type { LiveItem } from '../types';
import { ChevronIcon } from './Icons';
import DelegationCard from './DelegationCard';

export function Markdown({ text }: { text: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[[rehypeHighlight, { ignoreMissing: true, detect: false }]]}
        components={{
          a: ({ node: _node, ...props }) => <a {...props} target="_blank" rel="noreferrer" />,
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

function UserBubble({ text }: { text: string }) {
  return (
    <div className="flex flex-col items-end gap-1">
      <div
        className="max-w-[85%] rounded-2xl rounded-tr-sm px-3.5 py-2 whitespace-pre-wrap break-words"
        style={{ background: 'var(--bubble-user)', color: 'var(--text)' }}
      >
        {text}
      </div>
    </div>
  );
}

function QueuedBubble({ text }: { text: string }) {
  return (
    <div className="flex flex-col items-end gap-1">
      <span className="text-[11px] font-semibold" style={{ color: 'var(--accent)' }}>
        排队中…
      </span>
      <div
        className="max-w-[85%] rounded-2xl rounded-tr-sm px-3.5 py-2 whitespace-pre-wrap break-words opacity-70"
        style={{ background: 'var(--bubble-user)', color: 'var(--text)' }}
      >
        {text}
      </div>
    </div>
  );
}

function AssistantBubble({ text, streaming, stopped }: { text: string; streaming?: boolean; stopped?: boolean }) {
  return (
    <div className="flex flex-col gap-1">
      <span className="flex items-center gap-2 text-[11px] font-semibold" style={{ color: 'var(--muted)' }}>
        TinyCoder
        {streaming && (
          <span className="inline-flex items-center gap-1 font-normal" style={{ color: 'var(--accent)' }}>
            <span className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-current" />
            生成中…
          </span>
        )}
        {stopped && (
          <span className="rounded px-1.5 py-[1px] text-[10px] font-semibold" style={{ background: 'var(--warn-bg)', color: 'var(--warn-text)' }}>
            已停止
          </span>
        )}
      </span>
      <div className="max-w-full">
        {text ? (
          <Markdown text={text} />
        ) : streaming ? (
          <span style={{ color: 'var(--faint)' }}>正在思考…</span>
        ) : null}
      </div>
    </div>
  );
}

interface ToolEntryProps {
  name: string;
  args: Record<string, unknown>;
  done: boolean;
  content?: string;
  elapsedMs?: number;
  ok?: boolean;
  denied?: boolean;
}

function ToolEntry({ name, args, done, content, elapsedMs, ok, denied }: ToolEntryProps) {
  const [expanded, setExpanded] = useState(false);
  let badgeText = '运行中';
  let badgeColor = 'var(--accent)';
  if (done) {
    if (denied) {
      badgeText = '已拒绝';
      badgeColor = 'var(--danger)';
    } else if (ok) {
      badgeText = '完成';
      badgeColor = 'var(--success)';
    } else {
      badgeText = '失败';
      badgeColor = 'var(--danger)';
    }
  }
  return (
    <div className="rounded-lg border text-xs" style={{ borderColor: 'var(--border)', background: 'var(--surface)' }}>
      <button
        type="button"
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left"
        onClick={() => setExpanded((v) => !v)}
      >
        <ChevronIcon size={13} className={expanded ? 'rotate-90 transition-transform' : 'transition-transform'} />
        <span className="font-semibold">{name}</span>
        <span className="min-w-0 flex-1 truncate" style={{ color: 'var(--muted)' }}>
          {argsSummary(args)}
        </span>
        {done && elapsedMs !== undefined && (
          <span style={{ color: 'var(--faint)' }}>{formatDuration(elapsedMs)}</span>
        )}
        <span className="shrink-0 font-semibold" style={{ color: badgeColor }}>
          {badgeText}
        </span>
      </button>
      {expanded && (
        <div className="border-t px-2.5 py-2" style={{ borderColor: 'var(--border)' }}>
          <div className="mb-1 font-semibold" style={{ color: 'var(--muted)' }}>
            参数
          </div>
          <pre
            className="scroll-thin max-h-48 overflow-auto rounded p-2 text-[11.5px] whitespace-pre-wrap break-all"
            style={{ background: 'var(--code-bg)' }}
          >
            {formatArgs(args) || '（无参数）'}
          </pre>
          {done && (
            <>
              <div className="mt-2 mb-1 font-semibold" style={{ color: 'var(--muted)' }}>
                结果
              </div>
              <pre
                className="scroll-thin max-h-64 overflow-auto rounded p-2 text-[11.5px] whitespace-pre-wrap break-all"
                style={{ background: 'var(--code-bg)' }}
              >
                {content || '（无输出）'}
              </pre>
            </>
          )}
        </div>
      )}
    </div>
  );
}

function renderChatItem(item: ChatItem) {
  if (item.kind === 'user') return <UserBubble key={item.id} text={item.text} />;
  if (item.kind === 'assistant') return <AssistantBubble key={item.id} text={item.text} />;
  if (item.kind === 'delegation') return <DelegationCard key={item.id} data={item} />;
  return (
    <ToolEntry
      key={item.id}
      name={item.name}
      args={item.args}
      done={item.done}
      content={item.content}
      elapsedMs={item.elapsedMs}
      ok={item.ok}
      denied={item.denied}
    />
  );
}

function renderLiveItem(item: LiveItem, stopped: boolean) {
  if (item.kind === 'user') return <UserBubble key={item.id} text={item.text} />;
  if (item.kind === 'assistant') {
    if (!item.text && !item.streaming) return null;
    return (
      <AssistantBubble
        key={item.id}
        text={item.text}
        streaming={item.streaming && !stopped}
        stopped={stopped && !item.streaming}
      />
    );
  }
  if (item.kind === 'delegation') return <DelegationCard key={item.id} data={item} />;
  return (
    <ToolEntry
      key={item.id}
      name={item.name}
      args={item.args}
      done={item.status === 'done'}
      content={item.content}
      elapsedMs={item.elapsedMs}
      ok={item.ok}
      denied={item.denied}
    />
  );
}

function EmptyState({ onChoose }: { onChoose: () => void }) {
  const workspace = useApp((s) => s.workspace);
  return (
    <div className="relative flex flex-1 flex-col items-center justify-center overflow-hidden px-8">
      <img
        src={logoUrl}
        alt=""
        aria-hidden
        draggable={false}
        className="pointer-events-none absolute top-1/2 left-1/2 h-[420px] w-[420px] -translate-x-1/2 -translate-y-1/2 opacity-[0.06]"
      />
      <img src={logoUrl} alt="TinyCoder" className="relative h-16 w-16 rounded-xl shadow-md" draggable={false} />
      <div className="relative mt-4 text-2xl font-bold tracking-tight">TinyCoder</div>
      <div className="relative mt-2 text-lg font-semibold" style={{ color: 'var(--muted)' }}>
        让代码从一句话开始
      </div>
      {workspace ? (
        <div className="relative mt-3 text-xs" style={{ color: 'var(--faint)' }}>
          描述你要构建的内容，Enter 发送，Shift+Enter 换行
        </div>
      ) : (
        <button type="button" className="btn btn-primary relative mt-5" onClick={onChoose}>
          选择工作区
        </button>
      )}
    </div>
  );
}

export default function ChatView() {
  const workspace = useApp((s) => s.workspace);
  const session = useApp((s) => s.session);
  const live = useApp((s) => s.live);
  const queuedMessages = useApp((s) => s.queuedMessages);
  const notices = useApp((s) => s.notices);
  const warnings = useApp((s) => s.warnings);
  const chooseWorkspace = useApp((s) => s.chooseWorkspace);
  const containerRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);

  const chatItems = useMemo(
    () => (session ? buildChatItems(session.messages, session.delegations || []) : []),
    [session?.messages, session?.delegations],
  );
  const showEmpty =
    chatItems.length === 0 && !live && queuedMessages.length === 0 && notices.length === 0 && warnings.length === 0;

  useEffect(() => {
    const el = containerRef.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [chatItems, live, queuedMessages, notices, warnings]);

  function onScroll() {
    const el = containerRef.current;
    if (!el) return;
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  }

  if (!workspace && !session) {
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        <EmptyState onChoose={() => void chooseWorkspace()} />
      </div>
    );
  }

  if (showEmpty) {
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        <EmptyState onChoose={() => void chooseWorkspace()} />
      </div>
    );
  }

  return (
    <div ref={containerRef} onScroll={onScroll} className="scroll-thin min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-[860px] flex-col gap-4 px-6 py-5">
        {chatItems.map(renderChatItem)}
        {live?.items.map((item) => renderLiveItem(item, Boolean(live.stopped)))}
        {queuedMessages.map((item) => (
          <QueuedBubble key={item.id} text={item.text} />
        ))}
        {warnings.map((warning, index) => (
          <div key={`warning-${index}`} className="notice-row notice-warn">
            已跳过损坏的会话文件：{warning}
          </div>
        ))}
        {notices.map((notice) => (
          <div key={notice.id} className={`notice-row notice-${notice.tone}`}>
            {notice.text}
          </div>
        ))}
      </div>
    </div>
  );
}
