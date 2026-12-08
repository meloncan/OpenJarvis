import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { ModelInfo } from '../types';

class MemoryStorage {
  private store = new Map<string, string>();

  getItem(key: string): string | null {
    return this.store.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    this.store.set(key, String(value));
  }
}

const model = (id: string): ModelInfo => ({
  id,
  object: 'model',
  created: 0,
  owned_by: 'openjarvis',
});

beforeEach(() => {
  vi.resetModules();
  (globalThis as unknown as { localStorage: MemoryStorage }).localStorage =
    new MemoryStorage();
});

afterEach(() => {
  (globalThis as unknown as { localStorage?: MemoryStorage }).localStorage =
    undefined;
});

describe('setModels', () => {
  it('does not select an embedding-only model', async () => {
    const { useAppStore } = await import('./store');

    useAppStore.getState().setModels([model('nomic-embed-text')]);

    expect(useAppStore.getState().selectedModel).toBe('');
  });

  it('clears a missing selection when no chat fallback exists', async () => {
    const { useAppStore } = await import('./store');
    useAppStore.getState().setSelectedModel('deleted-chat-model');

    useAppStore.getState().setModels([model('nomic-embed-text')]);

    expect(useAppStore.getState().selectedModel).toBe('');
  });

  it('replaces an embedding selection with an available chat model', async () => {
    const { useAppStore } = await import('./store');
    useAppStore.getState().setSelectedModel('all-minilm:latest');

    useAppStore.getState().setModels([
      model('all-minilm:latest'),
      model('qwen3.5:4b'),
    ]);

    expect(useAppStore.getState().selectedModel).toBe('qwen3.5:4b');
  });

  // [custom] startup default
  it('selects claudecli:haiku on startup when the server offers it', async () => {
    const { useAppStore } = await import('./store');
    useAppStore.getState().setSelectedModel('');
    useAppStore.getState().setModels([
      model('claudecli:sonnet'),
      model('claudecli:haiku'),
      model('claudecli:opus'),
    ]);
    expect(useAppStore.getState().selectedModel).toBe('claudecli:haiku');
  });

  it('falls back to the first chat model without claudecli:haiku', async () => {
    const { useAppStore } = await import('./store');
    useAppStore.getState().setSelectedModel('');
    useAppStore.getState().setModels([model('qwen3.5:9b'), model('qwen3.5:4b')]);
    expect(useAppStore.getState().selectedModel).toBe('qwen3.5:9b');
  });

  it('keeps an explicit Settings default over claudecli:haiku', async () => {
    const { preferredChatModel } = await import('./store');
    expect(preferredChatModel(['claudecli:haiku', 'claudecli:opus'], 'claudecli:opus')).toBe(
      'claudecli:opus',
    );
    expect(preferredChatModel(['claudecli:sonnet', 'claudecli:haiku'], '')).toBe(
      'claudecli:haiku',
    );
    expect(preferredChatModel(['qwen3.5:9b'], '')).toBeUndefined();
  });
});
