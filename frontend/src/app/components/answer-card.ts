import { Component, computed, input, output, signal } from '@angular/core';

import { AskResponse } from '../models';
import { PlotlyChart } from './plotly-chart';

const LABELS: Record<string, string> = {
  chiffre_affaires: "Chiffre d'affaires",
  quantite_vendue: 'Quantité vendue',
  quantite: 'Quantité',
  panier_moyen: 'Panier moyen',
  date_paiement: 'Date de paiement',
  nombre_commandes: 'Nombre de commandes',
  nombre_clients: 'Nombre de clients',
  categorie: 'Catégorie',
  moyen_paiement: 'Moyen de paiement',
  date_commande: 'Date de commande',
  prix_unitaire: 'Prix unitaire',
  commande_id: 'N° de commande',
};

const PREVIEW_ROWS = 10;

export function columnLabel(column: string): string {
  const label = LABELS[column] ?? column.replaceAll('_', ' ');
  return label.charAt(0).toUpperCase() + label.slice(1);
}

export function formatCell(value: unknown, column: string): string {
  if (value === null || value === undefined) {
    return '—';
  }
  if (typeof value === 'number') {
    const money = /chiffre|montant|prix|panier/.test(column);
    const text = value.toLocaleString('fr-FR', {
      minimumFractionDigits: money ? 2 : 0,
      maximumFractionDigits: 2,
    });
    return money ? `${text} €` : text;
  }
  if (typeof value === 'string' && /^\d{4}-\d{2}-\d{2}/.test(value)) {
    const date = new Date(value);
    if (column === 'mois') {
      return date.toLocaleDateString('fr-FR', { month: 'long', year: 'numeric' });
    }
    return date.toLocaleDateString('fr-FR');
  }
  return String(value);
}

/** Construit un CSV compatible Excel (séparateur « ; », BOM UTF-8). */
export function toCsv(columns: string[], rows: Record<string, unknown>[]): string {
  const escape = (value: unknown): string => {
    if (value === null || value === undefined) {
      return '';
    }
    const text = typeof value === 'number' ? String(value).replace('.', ',') : String(value);
    return /[";\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
  };
  const lines = [columns.map(escape).join(';'), ...rows.map((row) => columns.map((c) => escape(row[c])).join(';'))];
  return '﻿' + lines.join('\r\n');
}

@Component({
  selector: 'app-answer-card',
  imports: [PlotlyChart],
  templateUrl: './answer-card.html',
  styleUrl: './answer-card.scss',
})
export class AnswerCard {
  readonly response = input.required<AskResponse>();
  readonly answered = input(false);
  readonly disabled = input(false);
  readonly choose = output<{ answer: string; label: string }>();

  readonly showAllRows = signal(false);
  readonly letters = ['A', 'B', 'C', 'D', 'E'];
  readonly columnLabel = columnLabel;
  readonly formatCell = formatCell;

  readonly warnings = computed(() =>
    this.response().anomalies.filter((a) => a.severity === 'warning' || a.type === 'tronque'),
  );
  readonly visibleRows = computed(() => {
    const rows = this.response().table_preview;
    return this.showAllRows() ? rows : rows.slice(0, PREVIEW_ROWS);
  });
  readonly hiddenRowCount = computed(() => Math.max(0, this.response().table_preview.length - PREVIEW_ROWS));
  readonly freeAnswer = signal('');

  isNumber(value: unknown): boolean {
    return typeof value === 'number';
  }

  pick(index: number, label: string): void {
    this.choose.emit({ answer: this.letters[index], label: `${this.letters[index]}. ${label}` });
  }

  sendFreeAnswer(): void {
    const text = this.freeAnswer().trim();
    if (text) {
      this.choose.emit({ answer: text, label: text });
      this.freeAnswer.set('');
    }
  }

  exportCsv(): void {
    const response = this.response();
    const csv = toCsv(response.columns, response.table_preview);
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = `datamind-${new Date().toISOString().slice(0, 19).replaceAll(':', '-')}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  }

  async copySql(): Promise<void> {
    const sql = this.response().sql;
    if (sql) {
      await navigator.clipboard?.writeText(sql);
    }
  }
}
