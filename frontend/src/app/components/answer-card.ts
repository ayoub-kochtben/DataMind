import { Component, computed, input, output, signal } from '@angular/core';

import { AskResponse } from '../models';
import { PlotlyChart } from './plotly-chart';

/** English labels for the demo schema's French column names (other names are humanized). */
const LABELS: Record<string, string> = {
  chiffre_affaires: 'Revenue',
  quantite_vendue: 'Quantity sold',
  quantite: 'Quantity',
  panier_moyen: 'Average basket',
  date_paiement: 'Payment date',
  nombre_commandes: 'Number of orders',
  nombre_clients: 'Number of customers',
  nombre_paiements: 'Number of payments',
  categorie: 'Category',
  produit: 'Product',
  client: 'Customer',
  mois: 'Month',
  montant: 'Amount',
  moyen_paiement: 'Payment method',
  date_commande: 'Order date',
  prix_unitaire: 'Unit price',
  prix: 'Price',
  commande_id: 'Order #',
  pays: 'Country',
  ville: 'City',
  nom: 'Name',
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
    const money = /chiffre|montant|prix|panier|revenue|amount|price|total/.test(column);
    const text = value.toLocaleString('en-US', {
      minimumFractionDigits: money ? 2 : 0,
      maximumFractionDigits: 2,
    });
    return money ? `€${text}` : text;
  }
  if (typeof value === 'string' && /^\d{4}-\d{2}-\d{2}/.test(value)) {
    const date = new Date(value);
    if (column === 'mois' || column === 'month') {
      return date.toLocaleDateString('en-US', { month: 'long', year: 'numeric' });
    }
    return date.toLocaleDateString('en-US');
  }
  return String(value);
}

/** Builds an Excel-friendly CSV (comma separator, UTF-8 BOM). */
export function toCsv(columns: string[], rows: Record<string, unknown>[]): string {
  const escape = (value: unknown): string => {
    if (value === null || value === undefined) {
      return '';
    }
    const text = String(value);
    return /[",\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
  };
  const lines = [columns.map(escape).join(','), ...rows.map((row) => columns.map((c) => escape(row[c])).join(','))];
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
