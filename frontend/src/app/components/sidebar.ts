import { Component, OnInit, inject, output, signal } from '@angular/core';

import { ApiService } from '../api.service';
import { ChatStore } from '../chat.store';
import { TableInfo } from '../models';

/** Panneau latéral : tables de la base et historique des questions. */
@Component({
  selector: 'app-sidebar',
  template: `
    <div class="brand">
      <div class="brand__logo" aria-hidden="true">◆</div>
      <div>
        <div class="brand__name">DataMind AI</div>
        <div class="brand__tag">Vos données, en français</div>
      </div>
    </div>

    <button type="button" class="new" (click)="startNew()">＋ Nouvelle conversation</button>

    <section>
      <div class="section__head">
        <h2>Tables de la base</h2>
        <button type="button" class="icon" title="Recharger le schéma" aria-label="Recharger le schéma"
                [disabled]="loading()" (click)="load(true)">↻</button>
      </div>
      @if (schemaError()) {
        <p class="muted">{{ schemaError() }}</p>
      }
      <ul class="tables">
        @for (t of tables(); track t.name) {
          <li>
            <button type="button" class="table" [attr.aria-expanded]="open() === t.name"
                    (click)="open.set(open() === t.name ? null : t.name)">
              <span>{{ t.name }}</span>
              @if (t.row_estimate) {
                <span class="count">{{ t.row_estimate.toLocaleString('fr-FR') }}</span>
              }
            </button>
            @if (open() === t.name) {
              @if (t.comment) {
                <p class="comment">{{ t.comment }}</p>
              }
              <ul class="columns">
                @for (c of t.columns; track c.name) {
                  <li [class.masked]="c.masked">
                    <span>{{ c.name }}@if (c.primary_key) { <b title="Clé primaire">🔑</b> }@if (c.masked) { <b title="Colonne sensible masquée">🔒</b> }</span>
                    <span class="type">{{ c.foreign_key ? '→ ' + c.foreign_key : c.type.toLowerCase() }}</span>
                  </li>
                }
              </ul>
            }
          </li>
        }
      </ul>
    </section>

    <section class="history">
      <h2>Questions récentes</h2>
      @if (!store.questions().length) {
        <p class="muted">Vos questions apparaîtront ici.</p>
      }
      <ul>
        @for (q of store.questions(); track q) {
          <li>
            <button type="button" class="question" [disabled]="store.busy()" (click)="ask.emit(q)" [title]="q">{{ q }}</button>
          </li>
        }
      </ul>
    </section>
  `,
  styleUrl: './sidebar.scss',
})
export class Sidebar implements OnInit {
  private readonly api = inject(ApiService);
  protected readonly store = inject(ChatStore);
  readonly ask = output<string>();
  readonly closeRequested = output<void>();

  readonly tables = signal<TableInfo[]>([]);
  readonly open = signal<string | null>(null);
  readonly loading = signal(false);
  readonly schemaError = signal<string | null>(null);

  ngOnInit(): void {
    void this.load(false);
  }

  async load(refresh: boolean): Promise<void> {
    this.loading.set(true);
    try {
      this.tables.set(await this.api.schema(refresh));
      this.schemaError.set(null);
    } catch (error) {
      this.schemaError.set(error instanceof Error ? error.message : 'Schéma indisponible.');
    } finally {
      this.loading.set(false);
    }
  }

  startNew(): void {
    this.store.newConversation();
    this.closeRequested.emit();
  }
}
