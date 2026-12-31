import { useState } from 'react';
import logoUrl from '../assets/logo.svg';
import { useApp } from '../store';

export default function Welcome() {
  const [apiKey, setApiKey] = useState('');
  const [showKey, setShowKey] = useState(false);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  async function save() {
    if (saving) return;
    if (!apiKey.trim()) {
      setError('请输入 API Key，或选择「稍后配置」');
      return;
    }
    setError('');
    setSaving(true);
    try {
      await useApp.getState().welcomeSaveKey(apiKey);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setSaving(false);
    }
  }

  async function skip() {
    if (saving) return;
    setSaving(true);
    try {
      await useApp.getState().welcomeSkip();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setSaving(false);
    }
  }

  return (
    <div className="flex h-full flex-col" style={{ background: 'var(--bg)', color: 'var(--text)' }}>
      <div className="app-drag flex h-10 shrink-0 items-center px-3 text-xs" style={{ color: 'var(--muted)' }}>
        TinyCoder
      </div>
      <div className="flex flex-1 flex-col items-center justify-center px-10 pb-10">
        <img src={logoUrl} alt="TinyCoder" className="h-24 w-24 rounded-xl shadow-lg" draggable={false} />
        <h1 className="mt-5 text-2xl font-bold tracking-tight">TinyCoder</h1>
        <p className="mt-2 text-center text-sm" style={{ color: 'var(--muted)' }}>
          在开始之前，请填写 DeepSeek API Key
        </p>

        <form
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
          className="mt-8 w-full max-w-[380px]"
        >
          <label className="mb-1.5 block text-xs font-medium" style={{ color: 'var(--muted)' }}>
            API Key
          </label>
          <div className="relative">
            <input
              className="input pr-16"
              type={showKey ? 'text' : 'password'}
              value={apiKey}
              onChange={(event) => {
                setApiKey(event.target.value);
                if (error) setError('');
              }}
              placeholder="sk-..."
              autoComplete="new-password"
              autoFocus
              disabled={saving}
            />
            <button
              type="button"
              className="btn btn-ghost absolute top-1/2 right-1 -translate-y-1/2 px-2 py-1 text-xs"
              onClick={() => setShowKey((value) => !value)}
              tabIndex={-1}
            >
              {showKey ? '隐藏' : '显示'}
            </button>
          </div>
          {error ? (
            <div className="mt-2 text-xs" style={{ color: 'var(--danger)' }}>
              {error}
            </div>
          ) : (
            <div className="mt-2 text-xs" style={{ color: 'var(--faint)' }}>
              保存到 ~/.tinycoder/config.json，也可使用环境变量 DEEPSEEK_API_KEY
            </div>
          )}
        </form>
      </div>

      <div className="shrink-0 px-10 pb-10">
        <button
          type="button"
          className="btn btn-primary h-11 w-full"
          disabled={saving}
          onClick={() => void save()}
        >
          {saving ? '正在保存…' : '保存并继续'}
        </button>
        <div className="mt-3 flex items-center justify-between">
          <button type="button" className="btn btn-ghost px-0 text-xs" disabled={saving} onClick={clearDraft}>
            返回
          </button>
          <button type="button" className="btn btn-ghost text-xs" disabled={saving} onClick={() => void skip()}>
            稍后配置
          </button>
        </div>
      </div>
    </div>
  );

  function clearDraft() {
    setApiKey('');
    setError('');
  }
}
