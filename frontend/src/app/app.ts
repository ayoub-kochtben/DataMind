import { Component, ElementRef, effect, inject, signal, viewChild } from '@angular/core';

import { ApiService } from './api.service';
import { ChatStore } from './chat.store';
import { AnswerCard } from './components/answer-card';
import { Sidebar } from './components/sidebar';
import { HealthInfo } from './models';

@Component({
  selector: 'app-root',
  imports: [Sidebar, AnswerCard],
  templateUrl: './app.html',
  styleUrl: './app.scss',
})
export class App {
  protected readonly store = inject(ChatStore);
  private readonly api = inject(ApiService);
  private readonly thread = viewChild<ElementRef<HTMLElement>>('thread');

  readonly draft = signal('');
  readonly sidebarOpen = signal(false);
  readonly health = signal<HealthInfo | null>(null);
  readonly suggestions = [
    'Quels sont les produits les plus vendus pendant les trois derniers mois ?',
    "Comment évolue le chiffre d'affaires mois par mois cette année ?",
    'Quelle est la répartition des ventes par catégorie ?',
    'Qui sont mes 10 meilleurs clients ?',
    "Quelle est la quantité totale vendue par produit l'année dernière ?",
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
