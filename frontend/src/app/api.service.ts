import { Injectable } from '@angular/core';

import { AskResponse, HealthInfo, Row, StreamEvent, TableInfo, TablePage } from './models';

/** Accès à l'API backend (chemins relatifs : proxy en développement, nginx en production). */
@Injectable({ providedIn: 'root' })
export class ApiService {
  private readonly base = '/api';

  /** Pose une question et diffuse la progression (SSE sur POST). */
  ask(question: string, conversationId: string, onEvent: (event: StreamEvent) => void): Promise<AskResponse> {
    return this.stream('/ask/stream', { question, conversation_id: conversationId }, onEvent);
  }

  /** Répond à une demande de clarification. */
  clarify(answer: string, conversationId: string, onEvent: (event: StreamEvent) => void): Promise<AskResponse> {
    return this.stream('/clarify/stream', { answer, conversation_id: conversationId }, onEvent);
  }

  async schema(refresh = false): Promise<TableInfo[]> {
    const response = await fetch(`${this.base}/schema${refresh ? '/refresh' : ''}`, {
      method: refresh ? 'POST' : 'GET',
    });
    if (!response.ok) {
      throw new Error('The database schema is unavailable right now.');
    }
    return (await response.json()).tables as TableInfo[];
  }

  // ------------------------------------------------------------ table editor
  async listRows(table: string, limit: number, offset: number, search: string): Promise<TablePage> {
    const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (search.trim()) {
      params.set('search', search.trim());
    }
    return (await this.json(`/tables/${encodeURIComponent(table)}/rows?${params}`)) as TablePage;
  }

  async insertRow(table: string, values: Row): Promise<Row> {
    return (await this.json(`/tables/${encodeURIComponent(table)}/rows`, 'POST', { values })) as Row;
  }

  async updateRow(table: string, id: unknown, values: Row): Promise<Row> {
    const path = `/tables/${encodeURIComponent(table)}/rows/${encodeURIComponent(String(id))}`;
    return (await this.json(path, 'PUT', { values })) as Row;
  }

  async deleteRow(table: string, id: unknown): Promise<void> {
    await this.json(`/tables/${encodeURIComponent(table)}/rows/${encodeURIComponent(String(id))}`, 'DELETE');
  }

  private async json(path: string, method = 'GET', body?: object): Promise<unknown> {
    let response: Response;
    try {
      response = await fetch(`${this.base}${path}`, {
        method,
        headers: body ? { 'Content-Type': 'application/json' } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      });
    } catch {
      throw new Error('Cannot reach the server. Check that the service is running.');
    }
    if (!response.ok) {
      let detail = 'The server ran into a problem. Please try again.';
      try {
        const payload = await response.json();
        if (typeof payload.detail === 'string') {
          detail = payload.detail;
        }
      } catch {
        /* corps illisible */
      }
      throw new Error(detail);
    }
    return response.status === 204 ? null : response.json();
  }

  /** Efface une conversation côté serveur (messages et mémoire). */
  async clearConversation(conversationId: string): Promise<void> {
    await this.json(`/history/${encodeURIComponent(conversationId)}`, 'DELETE');
  }

  async health(): Promise<HealthInfo | null> {
    try {
      const response = await fetch(`${this.base}/health`);
      return response.ok ? ((await response.json()) as HealthInfo) : null;
    } catch {
      return null;
    }
  }

  private async stream(path: string, body: object, onEvent: (event: StreamEvent) => void): Promise<AskResponse> {
    let response: Response;
    try {
      response = await fetch(`${this.base}${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify(body),
      });
    } catch {
      throw new Error('Cannot reach the server. Check that the service is running.');
    }
    if (!response.ok || !response.body) {
      throw new Error(await this.readableError(response));
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let result: AskResponse | null = null;
    for (;;) {
      const { value, done } = await reader.read();
      if (done) {
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      let separator = buffer.indexOf('\n\n');
      while (separator >= 0) {
        const chunk = buffer.slice(0, separator);
        buffer = buffer.slice(separator + 2);
        const dataLine = chunk.split('\n').find((line) => line.startsWith('data: '));
        if (dataLine) {
          const event = JSON.parse(dataLine.slice(6)) as StreamEvent;
          onEvent(event);
          if (event.type === 'result') {
            result = event.data;
          }
        }
        separator = buffer.indexOf('\n\n');
      }
    }
    if (!result) {
      throw new Error('The server response was interrupted. Please try again.');
    }
    return result;
  }

  private async readableError(response: Response): Promise<string> {
    if (response.status === 409) {
      return 'This clarification question has already been answered.';
    }
    if (response.status === 422) {
      return 'The question is empty or too long.';
    }
    try {
      const detail = (await response.json()).detail;
      if (typeof detail === 'string') {
        return detail;
      }
    } catch {
      /* corps illisible : message générique */
    }
    return 'The server ran into a problem. Please try again in a moment.';
  }
}
