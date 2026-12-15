import { Component, ElementRef, effect, inject, signal, viewChild } from '@angular/core';

import { ApiService } from './api.service';
import { ChatStore } from './chat.store';
import { AnswerCard } from './components/answer-card';
import { Sidebar } from './components/sidebar';
import { TableEditor } from './components/table-editor';
import { HealthInfo } from './models';

@Component({
  selector: 'app-root',
  imports: [Sidebar, AnswerCard, TableEditor],
  templateUrl: './app.html',
  styleUrl: './app.scss',
})
export class App {
  protected readonly store = inject(ChatStore);
  private readonly api = inject(ApiService);
  private readonly thread = viewChild<ElementRef<HTMLElement>>('thread');

  readonly draft = signal('');
  readonly sidebarOpen = signal(false);
  readonly openTable = signal<string | null>(null);
  readonly health = signal<HealthInfo | null>(null);
  readonly suggestions = [
    'What are the best-selling products over the last three months?',
    'How is revenue trending month by month this year?',
    'What is the breakdown of sales by category?',
    'Who are my top 10 customers?',
    'What is the total quantity sold per product last year?',
  ];

  constructor() {
    void this.api.health().then((h) => this.health.set(h));
    effect(() => {
      this.store.messages();
      queueMicrotask(() => {
        const el = this.thread()?.nativeElement;
        el?.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
      });
    });
  }

  send(text?: string): void {
    const question = (text ?? this.draft()).trim();
    if (!question || this.store.busy()) {
      return;
    }
    this.draft.set('');
    this.sidebarOpen.set(false);
    void this.store.ask(question);
  }

  onKeydown(event: KeyboardEvent): void {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      this.send();
    }
  }
}
