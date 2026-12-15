import { Component, computed, effect, inject, input, output, signal } from '@angular/core';

import { ApiService } from '../api.service';
import { EditorColumn, Row, TablePage } from '../models';

const PAGE_SIZE = 50;
const MASK = '•••';

type FormMode = { kind: 'add' } | { kind: 'edit'; id: unknown };

/** Éditeur graphique d'une table : parcourir, ajouter, modifier, supprimer des lignes. */
@Component({
  selector: 'app-table-editor',
  templateUrl: './table-editor.html',
  styleUrl: './table-editor.scss',
})
export class TableEditor {
  private readonly api = inject(ApiService);

  readonly table = input.required<string>();
  readonly closed = output<void>();
  readonly changed = output<void>();

  readonly page = signal<TablePage | null>(null);
  readonly loading = signal(false);
  readonly error = signal<string | null>(null);
  readonly notice = signal<string | null>(null);
  readonly search = signal('');
  readonly offset = signal(0);

  readonly form = signal<FormMode | null>(null);
  readonly formValues = signal<Record<string, string>>({});
  readonly formError = signal<string | null>(null);
  readonly saving = signal(false);
  readonly toDelete = signal<Row | null>(null);

  readonly rangeLabel = computed(() => {
    const p = this.page();
    if (!p || !p.total) {
      return '0 rows';
    }
    const end = Math.min(p.offset + p.rows.length, p.total);
    return `${(p.offset + 1).toLocaleString('en-US')}–${end.toLocaleString('en-US')} of ${p.total.toLocaleString('en-US')}`;
  });
  readonly hasPrev = computed(() => (this.page()?.offset ?? 0) > 0);
  readonly hasNext = computed(() => {
    const p = this.page();
    return !!p && p.offset + p.rows.length < p.total;
  });
  readonly editableColumns = computed(() => {
    const mode = this.form();
    return (this.page()?.columns ?? []).filter((c) => !(c.primary_key && mode?.kind === 'edit'));
  });

  private searchTimer: ReturnType<typeof setTimeout> | undefined;

  constructor() {
    effect(() => {
      this.table();
      this.offset.set(0);
      this.search.set('');
      this.form.set(null);
      this.toDelete.set(null);
      void this.load();
    });
  }

  async load(): Promise<void> {
    this.loading.set(true);
    this.error.set(null);
    try {
      this.page.set(await this.api.listRows(this.table(), PAGE_SIZE, this.offset(), this.search()));
    } catch (e) {
      this.error.set(this.message(e));
    } finally {
      this.loading.set(false);
    }
  }

  onSearch(value: string): void {
    this.search.set(value);
    clearTimeout(this.searchTimer);
    this.searchTimer = setTimeout(() => {
      this.offset.set(0);
      void this.load();
    }, 300);
  }

  go(delta: number): void {
    this.offset.set(Math.max(0, this.offset() + delta * PAGE_SIZE));
    void this.load();
  }

  // ------------------------------------------------------------------ formulaire
  openAdd(): void {
    const values: Record<string, string> = {};
    for (const c of this.page()?.columns ?? []) {
      values[c.name] = '';
    }
    this.formValues.set(values);
    this.formError.set(null);
    this.form.set({ kind: 'add' });
  }

  openEdit(row: Row): void {
    const page = this.page();
    if (!page) {
      return;
    }
    const values: Record<string, string> = {};
    for (const c of page.columns) {
      values[c.name] = this.toInput(row[c.name], c);
    }
    this.formValues.set(values);
    this.formError.set(null);
    this.form.set({ kind: 'edit', id: row[page.primary_key] });
  }

  setValue(column: string, value: string): void {
    this.formValues.update((v) => ({ ...v, [column]: value }));
  }

  async save(): Promise<void> {
    const mode = this.form();
    const page = this.page();
    if (!mode || !page) {
      return;
    }
    const values: Row = {};
    for (const c of this.editableColumns()) {
      const value = this.formValues()[c.name] ?? '';
      if (mode.kind === 'add' && c.primary_key && value === '') {
        continue; // identifiant attribué automatiquement
      }
      values[c.name] = value === '' ? null : value;
    }
    this.saving.set(true);
    this.formError.set(null);
    try {
      if (mode.kind === 'add') {
        const row = await this.api.insertRow(page.table, values);
        this.flash(`Row #${String(row[page.primary_key])} added.`);
      } else {
        await this.api.updateRow(page.table, mode.id, values);
        this.flash(`Row #${String(mode.id)} updated.`);
      }
      this.form.set(null);
      this.changed.emit();
      await this.load();
    } catch (e) {
      this.formError.set(this.message(e));
    } finally {
      this.saving.set(false);
    }
  }

  // ---------------------------------------------------------------- suppression
  async confirmDelete(): Promise<void> {
    const row = this.toDelete();
    const page = this.page();
    if (!row || !page) {
      return;
    }
    const id = row[page.primary_key];
    this.saving.set(true);
    try {
      await this.api.deleteRow(page.table, id);
      this.toDelete.set(null);
      this.flash(`Row #${String(id)} deleted.`);
      this.changed.emit();
      if (page.rows.length === 1 && this.offset() > 0) {
        this.offset.set(this.offset() - PAGE_SIZE);
      }
      await this.load();
    } catch (e) {
      this.toDelete.set(null);
      this.error.set(this.message(e));
    } finally {
      this.saving.set(false);
    }
  }

  /** Ferme la fenêtre si l'on clique sur le fond (ne renvoie rien : un `false` annulerait le clic). */
  onBackdrop(event: MouseEvent, dialog: 'form' | 'delete'): void {
    if (event.target === event.currentTarget) {
      if (dialog === 'form') {
        this.form.set(null);
      } else {
        this.toDelete.set(null);
      }
    }
  }

  // ------------------------------------------------------------------ affichage
  display(value: unknown, column: EditorColumn): string {
    if (value === null || value === undefined) {
      return '—';
    }
    if (column.input_type === 'boolean') {
      return value ? 'Yes' : 'No';
    }
    if (column.input_type === 'number' && typeof value === 'number') {
      return value.toLocaleString('en-US', { maximumFractionDigits: 2 });
    }
    return String(value);
  }

  inputType(column: EditorColumn): string {
    return { integer: 'number', number: 'number', date: 'date', datetime: 'datetime-local', boolean: 'select', text: 'text' }[
      column.input_type
    ];
  }

  required(column: EditorColumn): boolean {
    return !column.nullable && !column.primary_key && !column.has_default;
  }

  private toInput(value: unknown, column: EditorColumn): string {
    if (value === null || value === undefined) {
      return '';
    }
    if (column.masked) {
      return MASK;
    }
    if (column.input_type === 'datetime') {
      return String(value).slice(0, 16);
    }
    return String(value);
  }

  private flash(text: string): void {
    this.notice.set(text);
    setTimeout(() => this.notice.set(null), 3000);
  }

  private message(e: unknown): string {
    return e instanceof Error ? e.message : 'Something went wrong.';
  }
}
