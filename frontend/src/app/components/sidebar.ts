import { Component, OnInit, inject, input, output, signal } from '@angular/core';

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
        <div class="brand__tag">Your data, in plain English</div>
      </div>
    </div>

    <button type="button" class="new" (click)="startNew()">＋ New conversation</button>

    <section>
      <div class="section__head">
        <h2>Database tables</h2>
        <button type="button" class="icon" title="Reload schema" aria-label="Reload schema"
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
                <span class="count">{{ t.row_estimate.toLocaleString('en-US') }}</span>
              }
            </button>
            @if (open() === t.name) {
              <button type="button" class="browse" [class.active]="activeTable() === t.name"
                      (click)="openTable.emit(t.name)">✎ Browse &amp; edit rows</button>
              @if (t.comment) {
                <p class="comment">{{ t.comment }}</p>
              }
              <ul class="columns">
                @for (c of t.columns; track c.name) {
                  <li [class.masked]="c.masked">
                    <span>{{ c.name }}@if (c.primary_key) { <b title="Primary key">🔑</b> }@if (c.masked) { <b title="Sensitive column (masked)">🔒</b> }</span>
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
      <h2>Recent questions</h2>
      @if (!store.questions().length) {
        <p class="muted">Your questions will appear here.</p>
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
  readonly openTable = output<string>();
  readonly activeTable = input<string | null>(null);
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
      this.schemaError.set(error instanceof Error ? error.message : 'Schema unavailable.');
    } finally {
      this.loading.set(false);
    }
  }

  startNew(): void {
    this.store.newConversation();
    this.closeRequested.emit();
  }
}
