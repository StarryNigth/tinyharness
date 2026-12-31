import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { useApp } from '../store';
import { commandToken, isCompleteCommand, matchCommands, moveIndex } from '../lib/slash';
import { FolderIcon, SendIcon, StopIcon } from './Icons';
import { basename } from './Sidebar';

function formatTokens(value: number): string {
  if (value >= 1000) return `${(value / 1000).toFixed(value >= 10000 ? 0 : 1)}k`;
  return String(value);
}

export default function Composer() {
  const settings = useApp((s) => s.settings);
  const context = useApp((s) => s.context);
  const commands = useApp((s) => s.commands);
  const permissionLabels = useApp((s) => s.permissionLabels);
  const workspace = useApp((s) => s.workspace);
  const running = useApp((s) => Boolean(s.live && s.live.running));
  const {
    sendMessage,
    stopTurn,
    selectModelProfile,
    changeReasoningLevel,
    changePermissionMode,
    openSettings,
    openWorkspace,
    chooseWorkspace,
  } = useApp.getState();

  const models = settings?.models || [];
  const activeProfile = models.find((item) => item.id === settings?.active_model_id) || models[0];

  const [input, setInput] = useState('');
  const [selected, setSelected] = useState(0);
  const [dismissedToken, setDismissedToken] = useState<string | null>(null);
  const [workspaceMenuOpen, setWorkspaceMenuOpen] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const workspaceMenuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!workspaceMenuOpen) return;
    const close = (event: MouseEvent) => {
      if (workspaceMenuRef.current && !workspaceMenuRef.current.contains(event.target as Node)) {
        setWorkspaceMenuOpen(false);
      }
    };
    window.addEventListener('mousedown', close);
    return () => window.removeEventListener('mousedown', close);
  }, [workspaceMenuOpen]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(160, Math.max(40, el.scrollHeight))}px`;
  }, [input]);

  const token = commandToken(input);
  const candidates = useMemo(() => matchCommands(input, commands), [input, commands]);
  const showPopup = Boolean(token && candidates.length > 0 && dismissedToken !== token);

  useEffect(() => {
    if (selected >= candidates.length) setSelected(0);
  }, [candidates.length, selected]);

  function updateInput(value: string) {
    setInput(value);
    setDismissedToken(null);
    setSelected(0);
  }

  async function submit() {
    const text = input.trim();
    if (!text) return;
    const exact = isCompleteCommand(text, commands);
    const canSendNormal = Boolean(settings?.has_api_key && workspace);
    if (exact || canSendNormal) {
      setInput('');
      setDismissedToken(null);
      setSelected(0);
      await sendMessage(text);
    } else {
      await sendMessage(text);
    }
  }

  function complete(name: string) {
    setInput(name);
    setDismissedToken(name);
    setSelected(0);
    textareaRef.current?.focus();
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (showPopup && token && candidates.length > 0) {
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        setSelected((index) => moveIndex(index, 1, candidates.length));
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        setSelected((index) => moveIndex(index, -1, candidates.length));
        return;
      }
      if (event.key === 'Tab') {
        event.preventDefault();
        const chosen = candidates[Math.min(selected, candidates.length - 1)];
        if (chosen) complete(chosen.name);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        setDismissedToken(token);
        return;
      }
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        const chosen = candidates[Math.min(selected, candidates.length - 1)];
        if (!chosen) return;
        if (input.trim().toLowerCase() === chosen.name.toLowerCase()) {
          void submit();
        } else {
          complete(chosen.name);
        }
        return;
      }
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      void submit();
    }
  }

  const contextText = context
    ? `${formatTokens(context.used_tokens)}/${formatTokens(context.window_tokens)} · ${context.percent.toFixed(1)}%`
    : '上下文 —';

  return (
    <div className="shrink-0 px-4 pb-3">
      <div className="mx-auto w-full max-w-[820px]">
        <div className="relative mb-1.5 flex items-center" ref={workspaceMenuRef}>
          <button
            type="button"
            className="btn btn-ghost h-7 px-2 text-xs"
            title={workspace || '选择工作区'}
            disabled={running}
            onClick={() => setWorkspaceMenuOpen((v) => !v)}
          >
            <FolderIcon size={13} />
            {workspace ? basename(workspace) : '选择工作区'}
          </button>
          {workspaceMenuOpen && (
            <div
              className="absolute bottom-full left-0 z-40 mb-1 min-w-[240px] rounded-lg border py-1 text-xs shadow-lg"
              style={{ background: 'var(--surface)', borderColor: 'var(--border)' }}
            >
              {(settings?.recent_workspaces || []).map((path) => (
                <button
                  key={path}
                  type="button"
                  className="block w-full truncate px-3 py-1.5 text-left hover:bg-[var(--hover)]"
                  style={{ fontWeight: path === workspace ? 600 : 400 }}
                  title={path}
                  onClick={() => {
                    setWorkspaceMenuOpen(false);
                    void openWorkspace(path);
                  }}
                >
                  {path}
                </button>
              ))}
              {(settings?.recent_workspaces || []).length > 0 && (
                <div className="my-1 border-t" style={{ borderColor: 'var(--border)' }} />
              )}
              <button
                type="button"
                className="block w-full px-3 py-1.5 text-left hover:bg-[var(--hover)]"
                onClick={() => {
                  setWorkspaceMenuOpen(false);
                  void chooseWorkspace();
                }}
              >
                添加工作区文件夹…
              </button>
            </div>
          )}
        </div>

        <div
          className="relative rounded-2xl border shadow-sm"
          style={{ background: 'var(--surface)', borderColor: 'var(--border-strong)' }}
        >
          {showPopup && (
            <div
              className="scroll-thin absolute right-0 bottom-full left-0 z-30 mb-2 max-h-[260px] overflow-y-auto rounded-xl border py-1 text-xs shadow-xl"
              style={{ background: 'var(--surface)', borderColor: 'var(--border)' }}
            >
              {candidates.map((command, index) => {
                const active = index === selected;
                return (
                  <button
                    key={command.name}
                    type="button"
                    className="flex w-full items-center gap-3 px-3 py-2 text-left"
                    style={{ background: active ? 'var(--selected)' : 'transparent' }}
                    onMouseEnter={() => setSelected(index)}
                    onMouseDown={(event) => {
                      event.preventDefault();
                      complete(command.name);
                    }}
                  >
                    <span className="font-semibold">{command.name}</span>
                    <span className="min-w-0 flex-1 truncate" style={{ color: 'var(--muted)' }}>
                      {command.description}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          <textarea
            ref={textareaRef}
            className="scroll-thin block max-h-[160px] w-full resize-none bg-transparent px-3.5 pt-3 pb-1 text-[13.5px] leading-relaxed outline-none"
            style={{ color: 'var(--text)' }}
            placeholder={
              running
                ? '当前激活运行中，Enter 排队发送，Shift+Enter 换行（Stop 只取消当前激活）'
                : '描述你想要构建的内容，Enter 发送，Shift+Enter 换行（输入 / 查看命令）'
            }
            rows={1}
            value={input}
            onChange={(event) => updateInput(event.target.value)}
            onKeyDown={onKeyDown}
          />

          <div className="flex items-center gap-1.5 px-2.5 pt-1 pb-2">
            <select
              className="h-7 rounded-md border bg-transparent px-1.5 text-xs outline-none"
              style={{ borderColor: 'var(--border)', color: 'var(--muted)' }}
              title="危险工具的审批模式"
              value={settings?.approval_mode || 'ask'}
              onChange={(event) => void changePermissionMode(event.target.value as 'ask' | 'workspace' | 'auto')}
            >
              {Object.entries(permissionLabels).map(([mode, label]) => (
                <option key={mode} value={mode}>
                  {label}
                </option>
              ))}
            </select>

            <button
              type="button"
              className="btn btn-ghost h-7 px-1.5 text-xs"
              title="当前上下文估算 tokens（点击查看上下文状态）"
              onClick={() => openSettings('context')}
            >
              {contextText}
            </button>

            <div className="flex-1" />

            <select
              className="h-7 max-w-[150px] rounded-md border bg-transparent px-1.5 text-xs outline-none"
              style={{ borderColor: 'var(--border)', color: 'var(--muted)' }}
              title="模型配置（切换后下一次运行生效）"
              value={activeProfile?.id || ''}
              disabled={models.length === 0}
              onChange={(event) => void selectModelProfile(event.target.value)}
            >
              {models.length === 0 && <option value="">未配置模型</option>}
              {models.map((profile) => (
                <option key={profile.id} value={profile.id}>
                  {profile.model_name}
                </option>
              ))}
            </select>

            <select
              className="h-7 w-[68px] rounded-md border bg-transparent px-1.5 text-xs outline-none"
              style={{ borderColor: 'var(--border)', color: 'var(--muted)' }}
              title="当前模型的推理强度"
              value={activeProfile?.reasoning_effort || 'default'}
              disabled={!activeProfile}
              onChange={(event) => void changeReasoningLevel(event.target.value as 'default' | 'low' | 'medium' | 'high')}
            >
              <option value="default">默认</option>
              <option value="low">低</option>
              <option value="medium">中</option>
              <option value="high">高</option>
            </select>

            {running ? (
              <button
                type="button"
                className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-white"
                style={{ background: 'var(--danger)' }}
                title="停止"
                onClick={() => void stopTurn()}
              >
                <StopIcon size={15} />
              </button>
            ) : (
              <button
                type="button"
                className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-white"
                style={{ background: input.trim() ? 'var(--accent)' : 'var(--border-strong)' }}
                title="发送"
                disabled={!input.trim()}
                onClick={() => void submit()}
              >
                <SendIcon size={16} />
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
