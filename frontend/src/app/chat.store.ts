import { Injectable, computed, inject, signal } from '@angular/core';

import { ApiService } from './api.service';
import { AskResponse, ChatMessage, StreamEvent } from './models';

const STORAGE_KEY = 'datamind.conversation';
const HISTORY_KEY = 'datamind.questions';

function newConversationId(): string {
  return crypto.randomUUID().replaceAll('-', '');
}

/** État de la conversation (signaux). */
@Injectable({ providedIn: 'root' })
export class ChatStore {
  private readonly api = inject(ApiService);
  private nextId = 1;

  readonly conversationId = signal<string>(localStorage.getItem(STORAGE_KEY) ?? newConversationId());
  readonly messages = signal<ChatMessage[]>([]);
  readonly busy = signal(false);
  readonly questions = signal<string[]>(JSON.parse(localStorage.getItem(HISTORY_KEY) ?? '[]') as string[]);
  readonly awaitingClarification = computed(() => {
    const last = this.messages().at(-1);
    return last?.role === 'assistant' && last.response.status === 'needs_clarification' && !last.answered;
  });

  constructor() {
    localStorage.setItem(STORAGE_KEY, this.conversationId());
  }

  async ask(question: string): Promise<void> {
    const text = question.trim();
    if (!text || this.busy()) {
      return;
    }
    this.rememberQuestion(text);
    this.push({ id: this.nextId++, role: 'user', text });
    await this.run((onEvent) => this.api.ask(text, this.conversationId(), onEvent));
  }

  async clarify(answer: string, label: string): Promise<void> {
    if (this.busy()) {
      return;
    }
    this.messages.update((list) =>
      list.map((m) => (m.role === 'assistant' && m.response.status === 'needs_clarification' ? { ...m, answered: true } : m)),
    );
    this.push({ id: this.nextId++, role: 'user', text: label });
    await this.run((onEvent) => this.api.clarify(answer, this.conversationId(), onEvent));
  }

  newConversation(): void {
    this.conversationId.set(newConversationId());
    localStorage.setItem(STORAGE_KEY, this.conversationId());
    this.messages.set([]);
  }

  private async run(call: (onEvent: (event: StreamEvent) => void) => Promise<AskResponse>): Promise<void> {
    this.busy.set(true);
    const pendingId = this.nextId++;
    this.push({ id: pendingId, role: 'pending', steps: [] });
    const onEvent = (event: StreamEvent): void => {
      if (event.type === 'progress') {
        this.messages.update((list) =>
          list.map((m) => (m.id === pendingId && m.role === 'pending' ? { ...m, steps: [...m.steps, event.message] } : m)),
        );
      }
    };
    let response: AskResponse;
    try {
      response = await call(onEvent);
    } catch (error) {
      response = {
        status: 'error',
        conversation_id: this.conversationId(),
        error: error instanceof Error ? error.message : 'Une erreur inattendue est survenue.',
        table_preview: [],
        columns: [],
        row_count: 0,
        truncated: false,
        anomalies: [],
      };
    }
    this.messages.update((list) => [
      ...list.filter((m) => m.id !== pendingId),
      { id: this.nextId++, role: 'assistant', response },
    ]);
    this.busy.set(false);
  }

  private push(message: ChatMessage): void {
    this.messages.update((list) => [...list, message]);
  }

  private rememberQuestion(question: string): void {
    const updated = [question, ...this.questions().filter((q) => q !== question)].slice(0, 30);
    this.questions.set(updated);
    localStorage.setItem(HISTORY_KEY, JSON.stringify(updated));
  }
}
