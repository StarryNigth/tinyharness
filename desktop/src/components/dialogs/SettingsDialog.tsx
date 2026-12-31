import { useEffect, useState, type FormEvent } from 'react';
import { useApp } from '../../store';
import type { ModelProfile, ReasoningEffort, SettingsTab, ThemeOption } from '../../types';
import { CloseIcon } from '../Icons';

const REASONING_LABELS: Array<{ value: ReasoningEffort; label: string }> = [
  { value: 'default', label: '默认' },
  { value: 'low', label: '低' },
  { value: 'medium', label: '中' },
  { value: 'high', label: '高' },
];

function newProfileId(): string {
  return `profile-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
}

const TABS: Array<{ id: SettingsTab; label: string }> = [
  { id: 'settings', label: '设置' },
  { id: 'memory', label: '记忆库' },
  { id: 'context', label: '上下文' },
];

export default function SettingsDialog() {
  const open = useApp((s) => s.settingsOpen);
  const tab = useApp((s) => s.settingsTab);
  const settings = useApp((s) => s.settings);
  const memory = useApp((s) => s.memory);
  const context = useApp((s) => s.context);
  const workspace = useApp((s) => s.workspace);
  const { closeSettings, setSettingsTab, saveSettings, saveMemory } = useApp.getState();

  const [profiles, setProfiles] = useState<ModelProfile[]>([]);
  const [activeId, setActiveId] = useState('');
  const [showKeys, setShowKeys] = useState<Record<string, boolean>>({});
  const [searchKey, setSearchKey] = useState('');
  const [theme, setTheme] = useState<ThemeOption>('system');
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<{ tone: 'info' | 'error'; text: string } | null>(null);

  const [memoryText, setMemoryText] = useState('');
  const [memoryDirty, setMemoryDirty] = useState(false);
  const [memorySaving, setMemorySaving] = useState(false);
  const [memoryMessage, setMemoryMessage] = useState('');

  useEffect(() => {
    if (!open || !settings) return;
    const nextProfiles: ModelProfile[] =
      settings.models !== undefined
        ? settings.models.map((profile) => ({ ...profile }))
        : [
            {
              id: 'default',
              model_name: settings.model_name || 'deepseek-flash',
              api_key: settings.api_key || '',
              base_url: settings.api_url || '',
              reasoning_effort: 'default',
            },
          ];
    setProfiles(nextProfiles);
    const nextActive =
      settings.active_model_id && nextProfiles.some((item) => item.id === settings.active_model_id)
        ? settings.active_model_id
        : nextProfiles[0]?.id || '';
    setActiveId(nextActive);
    setSearchKey(settings.search_api_key || '');
    setTheme(settings.theme || 'system');
    setFeedback(null);
  }, [open, settings]);

  useEffect(() => {
    if (!open) return;
    if (!memoryDirty) setMemoryText(memory);
  }, [open, memory, tab, memoryDirty]);

  useEffect(() => {
    if (open) {
      setMemoryDirty(false);
      setMemoryMessage('');
      setShowKeys({});
    }
  }, [open, tab]);

  if (!open) return null;

  function updateProfile(id: string, patch: Partial<ModelProfile>) {
    setProfiles((list) => list.map((item) => (item.id === id ? { ...item, ...patch } : item)));
  }

  function addProfile() {
    const profile: ModelProfile = {
      id: newProfileId(),
      model_name: 'deepseek-flash',
      api_key: '',
      base_url: '',
      reasoning_effort: 'default',
    };
    setProfiles((list) => [...list, profile]);
    setActiveId((current) => current || profile.id);
  }

  function removeProfile(id: string) {
    const remaining = profiles.filter((item) => item.id !== id);
    setProfiles(remaining);
    if (activeId === id) setActiveId(remaining[0]?.id || '');
  }

  async function onSaveSettings(event: FormEvent) {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    setFeedback(null);
    try {
      const nextActive = profiles.some((item) => item.id === activeId) ? activeId : profiles[0]?.id || '';
      await saveSettings({
        models: profiles,
        active_model_id: nextActive,
        search_api_key: searchKey,
        theme,
      });
      setFeedback({ tone: 'info', text: '设置已保存，下一次运行生效' });
    } catch (error) {
      setFeedback({ tone: 'error', text: `保存失败：${error instanceof Error ? error.message : String(error)}` });
    } finally {
      setSaving(false);
    }
  }

  async function onSaveMemory() {
    if (memorySaving || !workspace) return;
    setMemorySaving(true);
    setMemoryMessage('');
    try {
      await saveMemory(memoryText);
      setMemoryDirty(false);
      setMemoryMessage('记忆库已保存');
    } catch (error) {
      setMemoryMessage(`保存失败：${error instanceof Error ? error.message : String(error)}`);
    } finally {
      setMemorySaving(false);
    }
  }

  return (
    <div className="dialog-overlay" onMouseDown={(event) => event.target === event.currentTarget && closeSettings()}>
      <div className="dialog-card w-[600px] max-w-full">
        <div
          className="flex items-center justify-between border-b px-4 py-3"
          style={{ borderColor: 'var(--border)' }}
        >
          <div className="flex items-center gap-1">
            {TABS.map((item) => {
              const active = item.id === tab;
              return (
                <button
                  key={item.id}
                  type="button"
                  className="rounded-lg px-3 py-1.5 text-xs"
                  style={{
                    background: active ? 'var(--selected)' : 'transparent',
                    fontWeight: active ? 600 : 400,
                    color: active ? 'var(--text)' : 'var(--muted)',
                  }}
                  onClick={() => setSettingsTab(item.id)}
                >
                  {item.label}
                </button>
              );
            })}
          </div>
          <button type="button" className="btn btn-ghost h-7 w-7 px-0" title="关闭" onClick={closeSettings}>
            <CloseIcon size={15} />
          </button>
        </div>

        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-4">
          {tab === 'settings' && (
            <form onSubmit={onSaveSettings} className="flex flex-col gap-3">
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold" style={{ color: 'var(--muted)' }}>
                  模型配置
                </span>
                <button
                  type="button"
                  className="btn btn-ghost h-7 px-2 text-xs"
                  onClick={addProfile}
                >
                  + 添加模型
                </button>
              </div>
              {profiles.length === 0 && (
                <div className="rounded-lg border px-3 py-2 text-xs" style={{ borderColor: 'var(--border)', color: 'var(--faint)' }}>
                  尚未配置模型，点击「添加模型」创建一条。
                </div>
              )}
              <div className="flex flex-col gap-2">
                {profiles.map((profile) => {
                  const active = profile.id === activeId;
                  const revealed = Boolean(showKeys[profile.id]);
                  return (
                    <div
                      key={profile.id}
                      className="rounded-lg border p-3"
                      style={{
                        borderColor: active ? 'var(--accent)' : 'var(--border)',
                        background: 'var(--surface)',
                      }}
                    >
                      <div className="mb-2 flex items-center justify-between gap-2">
                        <label className="flex items-center gap-1.5 text-xs font-semibold" style={{ color: 'var(--text)' }}>
                          <input
                            type="radio"
                            name="active-model-profile"
                            checked={active}
                            onChange={() => setActiveId(profile.id)}
                          />
                          {active ? '当前使用' : '设为当前'}
                        </label>
                        <button
                          type="button"
                          className="btn btn-ghost h-6 px-2 text-xs"
                          style={{ color: 'var(--danger)' }}
                          onClick={() => removeProfile(profile.id)}
                        >
                          删除
                        </button>
                      </div>
                      <div className="grid grid-cols-2 gap-2">
                        <div>
                          <label className="mb-1 block text-[11px]" style={{ color: 'var(--muted)' }}>
                            模型名
                          </label>
                          <input
                            className="input"
                            value={profile.model_name}
                            onChange={(event) => updateProfile(profile.id, { model_name: event.target.value })}
                            placeholder="deepseek-flash"
                          />
                        </div>
                        <div>
                          <label className="mb-1 block text-[11px]" style={{ color: 'var(--muted)' }}>
                            Base URL
                          </label>
                          <input
                            className="input"
                            value={profile.base_url}
                            onChange={(event) => updateProfile(profile.id, { base_url: event.target.value })}
                            placeholder="https://api.deepseek.com（留空使用默认）"
                          />
                        </div>
                        <div>
                          <label className="mb-1 block text-[11px]" style={{ color: 'var(--muted)' }}>
                            API Key
                          </label>
                          <div className="relative">
                            <input
                              className="input pr-14"
                              type={revealed ? 'text' : 'password'}
                              value={profile.api_key}
                              onChange={(event) => updateProfile(profile.id, { api_key: event.target.value })}
                              placeholder="DEEPSEEK_API_KEY"
                              autoComplete="new-password"
                            />
                            <button
                              type="button"
                              className="btn btn-ghost absolute top-1/2 right-1 -translate-y-1/2 px-2 py-1 text-xs"
                              onClick={() =>
                                setShowKeys((current) => ({ ...current, [profile.id]: !revealed }))
                              }
                            >
                              {revealed ? '隐藏' : '显示'}
                            </button>
                          </div>
                        </div>
                        <div>
                          <label className="mb-1 block text-[11px]" style={{ color: 'var(--muted)' }}>
                            推理强度
                          </label>
                          <select
                            className="input"
                            value={profile.reasoning_effort || 'default'}
                            onChange={(event) =>
                              updateProfile(profile.id, {
                                reasoning_effort: event.target.value as ReasoningEffort,
                              })
                            }
                          >
                            {REASONING_LABELS.map((item) => (
                              <option key={item.value} value={item.value}>
                                {item.label}
                              </option>
                            ))}
                          </select>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
              <div>
                <label className="mb-1 block text-xs font-medium" style={{ color: 'var(--muted)' }}>
                  搜索 Key
                </label>
                <input
                  className="input"
                  value={searchKey}
                  onChange={(event) => setSearchKey(event.target.value)}
                  placeholder="TAVILY_API_KEY（留空使用免密钥的 DuckDuckGo）"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs font-medium" style={{ color: 'var(--muted)' }}>
                  主题
                </label>
                <select
                  className="input"
                  value={theme}
                  onChange={(event) => setTheme(event.target.value as ThemeOption)}
                >
                  <option value="system">跟随系统</option>
                  <option value="light">浅色</option>
                  <option value="dark">深色</option>
                </select>
              </div>
              <div className="mt-1 flex items-center justify-between">
                <span
                  className="text-xs"
                  style={{ color: feedback?.tone === 'error' ? 'var(--danger)' : 'var(--muted)' }}
                >
                  {feedback?.text || '保存到 ~/.tinycoder/config.json，无需重启'}
                </span>
                <button type="submit" className="btn btn-primary" disabled={saving}>
                  {saving ? '保存中…' : '保存设置'}
                </button>
              </div>
            </form>
          )}

          {tab === 'memory' && (
            <div className="flex h-full min-h-[320px] flex-col gap-2">
              <div className="text-xs" style={{ color: 'var(--muted)' }}>
                {workspace ? `文件：${workspace}\\.tinycoder\\memory.md` : '请先选择工作区'}
              </div>
              <textarea
                className="scroll-thin input min-h-[240px] flex-1 resize-none font-mono text-xs"
                value={memoryText}
                disabled={!workspace}
                onChange={(event) => {
                  setMemoryText(event.target.value);
                  setMemoryDirty(true);
                  setMemoryMessage('');
                }}
                placeholder="（暂无记忆内容）"
              />
              <div className="flex items-center justify-between">
                <span className="text-xs" style={{ color: 'var(--muted)' }}>
                  {memoryMessage || (memoryDirty ? '有未保存的修改' : '保存到「remember」工具写入的同一文件')}
                </span>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={!workspace || memorySaving || !memoryDirty}
                  onClick={() => void onSaveMemory()}
                >
                  {memorySaving ? '保存中…' : '保存记忆库'}
                </button>
              </div>
            </div>
          )}

          {tab === 'context' && (
            <div className="flex flex-col gap-2 text-xs">
              {!context ? (
                <div style={{ color: 'var(--faint)' }}>暂无上下文数据（请先选择工作区）</div>
              ) : (
                <>
                  <div className="grid grid-cols-2 gap-x-4 gap-y-2">
                    <div className="flex justify-between border-b pb-1.5" style={{ borderColor: 'var(--border)' }}>
                      <span style={{ color: 'var(--muted)' }}>消息条数</span>
                      <span>{context.message_count}</span>
                    </div>
                    <div className="flex justify-between border-b pb-1.5" style={{ borderColor: 'var(--border)' }}>
                      <span style={{ color: 'var(--muted)' }}>估算输入 tokens</span>
                      <span>
                        {context.used_tokens.toLocaleString('en-US')}（{context.percent.toFixed(1)}%）
                      </span>
                    </div>
                    <div className="flex justify-between border-b pb-1.5" style={{ borderColor: 'var(--border)' }}>
                      <span style={{ color: 'var(--muted)' }}>窗口大小</span>
                      <span>{context.window_tokens.toLocaleString('en-US')} tokens</span>
                    </div>
                    <div className="flex justify-between border-b pb-1.5" style={{ borderColor: 'var(--border)' }}>
                      <span style={{ color: 'var(--muted)' }}>压缩触发线</span>
                      <span>
                        {context.trigger_tokens.toLocaleString('en-US')}（{Math.round(context.trigger_ratio * 100)}%）
                      </span>
                    </div>
                    <div className="flex justify-between border-b pb-1.5" style={{ borderColor: 'var(--border)' }}>
                      <span style={{ color: 'var(--muted)' }}>摘要长度</span>
                      <span>{context.summary_tokens.toLocaleString('en-US')} tokens</span>
                    </div>
                    <div className="flex justify-between border-b pb-1.5" style={{ borderColor: 'var(--border)' }}>
                      <span style={{ color: 'var(--muted)' }}>自动摘要</span>
                      <span>{context.summary_enabled ? '开启' : '关闭'}</span>
                    </div>
                  </div>
                  <div className="flex justify-between border-b pb-1.5" style={{ borderColor: 'var(--border)' }}>
                    <span style={{ color: 'var(--muted)' }}>最近压缩快照</span>
                    <span className="truncate pl-3" title={context.snapshots[context.snapshots.length - 1] || ''}>
                      {context.snapshots[context.snapshots.length - 1] || '（暂无）'}
                    </span>
                  </div>
                  <div className="mt-1 font-semibold" style={{ color: 'var(--muted)' }}>
                    旧对话摘要
                  </div>
                  <pre
                    className="scroll-thin max-h-56 overflow-auto rounded-lg p-2.5 text-xs whitespace-pre-wrap break-words"
                    style={{ background: 'var(--surface-alt)', border: '1px solid var(--border)', color: 'var(--text)' }}
                  >
                    {context.summary || '（暂无摘要）'}
                  </pre>
                </>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
