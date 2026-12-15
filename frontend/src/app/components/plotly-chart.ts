import { Component, ElementRef, OnDestroy, effect, input, viewChild } from '@angular/core';

import { PlotlySpec } from '../models';

/** Sous-ensemble de l'API plotly.js utilisé ici. */
interface PlotlyApi {
  react(root: HTMLElement, data: unknown[], layout: Record<string, unknown>, config: Record<string, unknown>): Promise<unknown>;
  purge(root: HTMLElement): void;
}

let plotlyPromise: Promise<PlotlyApi> | null = null;

/** Charge plotly.js à la demande (bundle séparé). */
function loadPlotly(): Promise<PlotlyApi> {
  plotlyPromise ??= import('plotly.js-dist-min').then((m) => {
    const mod = m as unknown as { default?: PlotlyApi } & PlotlyApi;
    return mod.default ?? mod;
  });
  return plotlyPromise;
}

/** Affiche une spécification Plotly produite par le backend. */
@Component({
  selector: 'app-plotly-chart',
  template: `<div #host class="chart" role="img" [attr.aria-label]="label()"></div>`,
  styles: `.chart { width: 100%; min-height: 320px; }`,
})
export class PlotlyChart implements OnDestroy {
  readonly spec = input.required<PlotlySpec>();
  readonly label = input('Graphique');
  private readonly host = viewChild.required<ElementRef<HTMLDivElement>>('host');
  private plotly: PlotlyApi | null = null;

  constructor() {
    effect(() => {
      const spec = this.spec();
      const element = this.host().nativeElement;
      void loadPlotly().then((plotly) => {
        this.plotly = plotly;
        const layout = { ...spec.layout, autosize: true };
        void plotly.react(element, spec.data, layout, {
          responsive: true,
          displaylogo: false,
          locale: 'fr',
          modeBarButtonsToRemove: ['lasso2d', 'select2d'],
          toImageButtonOptions: { filename: 'datamind-graphique' },
        });
      });
    });
  }

  ngOnDestroy(): void {
    this.plotly?.purge(this.host().nativeElement);
  }
}
