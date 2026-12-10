/**
 * 原生宽屏数据图视图（v90，基于仓库已安装的 ECharts 6.1 按需异步拆包）：
 * - 通过动态 import('echarts/core') 拆入独立 vendor-echarts 分块，不进入首屏包；
 * - 从 tokens.css 读取暖石深浅双主题图表色板，主题切换实时重绘不闪屏；
 * - 支持柱状/堆叠柱/折线/面积/散点、双 Y 轴、水平参考线与顶部实测 KPI，点选柱/点可联动外壳摘录与追问。
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import type {
  NativeCanvasTone,
  NativeChartKpi,
  NativeChartRefLine,
  NativeChartSeries,
  NativeChartSpec,
  NativeChartView as ChartViewData,
  NativeKvItem,
} from '@shared/api.interface';
import type { NativeCanvasSelection } from './NativeFlowView';
import type { EChartsInstance } from './echartsRuntime';
import { capCanvasMeta, formatCanvasNumber } from './canvasDoc';

export interface NativeChartViewProps {
  spec: NativeChartSpec;
  view: ChartViewData;
  theme: 'light' | 'dark';
  standalone: boolean;
  hasFallbackImages?: boolean;
  onSelect: (item: NativeCanvasSelection | null) => void;
  onError?: () => void;
}

interface ChartPalette {
  colors: string[];
  tone: Record<NativeCanvasTone, string>;
  grid: string;
  axis: string;
  text: string;
  tipBg: string;
  tipLine: string;
}

function readPalette(el: HTMLElement, theme: 'light' | 'dark'): ChartPalette {
  const cs = window.getComputedStyle(el);
  const dark = theme === 'dark';
  const pick = (name: string, lightFallback: string, darkFallback: string): string =>
    cs.getPropertyValue(name).trim() || (dark ? darkFallback : lightFallback);
  const c1 = pick('--cv-chart-1', '#1F54C7', '#68A2FF');
  const c2 = pick('--cv-chart-2', '#147548', '#3DD68C');
  const c3 = pick('--cv-chart-3', '#C25E00', '#F5A524');
  const c4 = pick('--cv-chart-4', '#B82626', '#F47276');
  const c5 = pick('--cv-chart-5', '#5E47C2', '#A78BFA');
  const c6 = pick('--cv-chart-6', '#64748B', '#9CA3AF');
  return {
    colors: [c1, c2, c3, c4, c5, c6],
    tone: {
      neutral: c6,
      blue: c1,
      ok: c2,
      warn: c3,
      red: c4,
    },
    grid: pick('--cv-chart-grid', 'rgba(28, 27, 24, 0.09)', 'rgba(245, 240, 230, 0.12)'),
    axis: pick('--cv-chart-axis', '#5B574E', '#A6A094'),
    text: pick('--t1', '#1C1B18', '#EFECE6'),
    tipBg: pick('--cv-chart-tip-bg', '#FFFFFF', '#1E1D1A'),
    tipLine: pick('--cv-chart-tip-line', 'rgba(28, 27, 24, 0.16)', 'rgba(245, 240, 230, 0.16)'),
  };
}

let echartsLoader: Promise<typeof import('./echartsRuntime')> | null = null;

function loadECharts(): Promise<typeof import('./echartsRuntime')> {
  if (!echartsLoader) {
    echartsLoader = import('./echartsRuntime').catch((err: unknown) => {
      echartsLoader = null;
      console.error('[canvas] echarts chunk load failed', err);
      throw err;
    });
  }
  return echartsLoader;
}

export const NativeChartView: React.FC<NativeChartViewProps> = ({
  spec,
  view,
  theme,
  standalone,
  hasFallbackImages = false,
  onSelect,
  onError,
}) => {
  const hostRef = useRef<HTMLDivElement>(null);
  const canvasBoxRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<EChartsInstance | null>(null);
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const viewRef = useRef(view);
  viewRef.current = view;
  const specRef = useRef(spec);
  specRef.current = spec;

  const [ready, setReady] = useState<boolean>(false);
  const [failed, setFailed] = useState<boolean>(false);
  const [retrySeq, setRetrySeq] = useState<number>(0);

  const hasSecondAxis: boolean = useMemo(
    () =>
      view.series.some((s: NativeChartSeries) => s.y_axis === 1) ||
      Boolean(view.lines?.some((ln: NativeChartRefLine) => ln.y_axis === 1)),
    [view.series, view.lines],
  );

  // 初始化 ECharts 实例并挂接容器尺寸自适应与点选事件
  useEffect(() => {
    let alive = true;
    const box = canvasBoxRef.current;
    if (!box) return undefined;
    let ro: ResizeObserver | null = null;

    void loadECharts()
      .then(({ echarts }) => {
        if (!alive || !canvasBoxRef.current) return;
        const inst = echarts.init(canvasBoxRef.current, undefined, { renderer: 'canvas' });
        chartRef.current = inst;
        inst.on('click', (params: { dataIndex?: number }) => {
          const idx = typeof params.dataIndex === 'number' ? params.dataIndex : -1;
          const curView = viewRef.current;
          const curSpec = specRef.current;
          if (idx < 0 || idx >= curView.x.length) return;
          const xLabel = curView.x[idx] || `#${idx + 1}`;
          const meta: NativeKvItem[] = [];
          const parts: string[] = [];
          for (const s of curView.series) {
            const val = s.data[idx] ?? null;
            const unit = s.y_axis === 1 ? (curSpec.y2_unit || '') : (curSpec.y_unit || '');
            const shown = `${formatCanvasNumber(val)}${unit ? ` ${unit}` : ''}`;
            meta.push({ k: s.name, v: shown });
            parts.push(`${s.name} ${shown}`);
          }
          onSelectRef.current({
            id: `pt-${idx}`,
            label: `${curSpec.x_label ? `${curSpec.x_label} ` : ''}${xLabel}`,
            detail: parts.join(' · '),
            meta: capCanvasMeta(meta),
          });
        });
        if (typeof ResizeObserver !== 'undefined') {
          ro = new ResizeObserver(() => {
            chartRef.current?.resize();
          });
          ro.observe(canvasBoxRef.current);
        }
        setFailed(false);
        setReady(true);
      })
      .catch(() => {
        if (!alive) return;
        setFailed(true);
        onError?.();
      });

    return () => {
      alive = false;
      ro?.disconnect();
      if (chartRef.current) {
        chartRef.current.dispose();
        chartRef.current = null;
      }
      setReady(false);
    };
  }, [onError, retrySeq]);

  // 数据、档位或深浅主题变化时就地刷新 ECharts option，避免闪烁和重建
  useEffect(() => {
    const inst = chartRef.current;
    const host = hostRef.current;
    if (!ready || !inst || !host) return;
    const pal = readPalette(host, theme);
    const boxW: number = canvasBoxRef.current?.clientWidth || 640;
    const compact: boolean = boxW < 440;
    // 按容器实际宽度与系列名估算图例折行数，动态预留 grid.bottom 防止窄屏图例压住 X 轴刻度
    const legendEstW: number = view.series.reduce(
      (acc: number, s: NativeChartSeries) => acc + 28 + Math.min(20, s.name.length) * 11 + (compact ? 10 : 14),
      0,
    );
    const legendRows: number = Math.max(1, Math.min(4, Math.ceil(legendEstW / Math.max(200, boxW - 24))));
    const gridBottom: number = 28 + legendRows * 22;
    const refLinesByAxis0 = (view.lines || []).filter((ln: NativeChartRefLine) => ln.y_axis !== 1);
    const refLinesByAxis1 = (view.lines || []).filter((ln: NativeChartRefLine) => ln.y_axis === 1);

    const buildMarkLine = (lines: NativeChartRefLine[]) =>
      lines.length
        ? {
            symbol: ['none', 'none'],
            silent: true,
            label: {
              position: 'insideEndTop' as const,
              color: pal.axis,
              fontSize: 11,
              formatter: (p: { name?: string }) => p.name || '',
            },
            data: lines.map((ln: NativeChartRefLine) => ({
              name: ln.label,
              yAxis: ln.value,
              lineStyle: {
                color: pal.tone[ln.tone] || pal.axis,
                width: 1.5,
                type: ln.dashed ? ('dashed' as const) : ('solid' as const),
              },
            })),
          }
        : undefined;

    const ecSeries: Record<string, unknown>[] = view.series.map((s: NativeChartSeries, idx: number) => {
      const color = s.tone && s.tone !== 'neutral' ? pal.tone[s.tone] : pal.colors[idx % pal.colors.length];
      const axisIndex = s.y_axis === 1 ? 1 : 0;

      if (s.type === 'bar') {
        return {
          name: s.name,
          type: 'bar',
          yAxisIndex: axisIndex,
          data: s.data,
          ...(s.stack ? { stack: s.stack } : {}),
          barMaxWidth: 28,
          itemStyle: {
            color,
            borderRadius: s.stack ? [0, 0, 0, 0] : [3, 3, 0, 0],
            opacity: 0.88,
          },
          emphasis: { focus: 'series' as const },
        };
      }
      if (s.type === 'scatter') {
        return {
          name: s.name,
          type: 'scatter',
          yAxisIndex: axisIndex,
          data: s.data,
          symbolSize: 8,
          itemStyle: { color },
        };
      }
      return {
        name: s.name,
        type: 'line',
        yAxisIndex: axisIndex,
        data: s.data,
        smooth: Boolean(s.smooth),
        showSymbol: view.x.length <= 16,
        symbolSize: 6,
        lineStyle: {
          color,
          width: 2,
          type: s.dashed ? ('dashed' as const) : ('solid' as const),
        },
        itemStyle: { color },
        ...(s.type === 'area' ? { areaStyle: { color, opacity: 0.14 } } : {}),
      };
    });

    // 参考线挂在独立的无图例空系列上，切换图例显隐不影响参考线，且无右轴数据系列时仍可绘出右轴参考线
    if (refLinesByAxis0.length) {
      ecSeries.push({
        type: 'line',
        yAxisIndex: 0,
        data: [],
        silent: true,
        tooltip: { show: false },
        legendHoverLink: false,
        animation: false,
        markLine: buildMarkLine(refLinesByAxis0),
      });
    }
    if (refLinesByAxis1.length) {
      ecSeries.push({
        type: 'line',
        yAxisIndex: 1,
        data: [],
        silent: true,
        tooltip: { show: false },
        legendHoverLink: false,
        animation: false,
        markLine: buildMarkLine(refLinesByAxis1),
      });
    }

    const yAxisList = [
      {
        type: 'value',
        name: spec.y_label || spec.y_unit || '',
        nameTextStyle: { color: pal.axis, fontSize: 11, padding: [0, 0, 0, 4] },
        axisLabel: { color: pal.axis, fontSize: 11 },
        splitLine: { lineStyle: { color: pal.grid } },
      },
      ...(hasSecondAxis
        ? [
            {
              type: 'value',
              name: spec.y2_label || spec.y2_unit || '',
              nameTextStyle: { color: pal.axis, fontSize: 11 },
              axisLabel: { color: pal.axis, fontSize: 11 },
              splitLine: { show: false },
            },
          ]
        : []),
    ];

    inst.setOption(
      {
        animationDuration: 240,
        color: pal.colors,
        tooltip: {
          trigger: 'axis',
          confine: true,
          backgroundColor: pal.tipBg,
          borderColor: pal.tipLine,
          borderWidth: 1,
          textStyle: { color: pal.text, fontSize: 12 },
          axisPointer: {
            type: view.series.some((s: NativeChartSeries) => s.type === 'bar') ? 'shadow' : 'line',
          },
        },
        legend: {
          data: view.series.map((s: NativeChartSeries) => s.name),
          bottom: 2,
          left: 'center',
          itemWidth: 10,
          itemHeight: 8,
          itemGap: compact ? 10 : 14,
          padding: [2, 4, 2, 4],
          textStyle: { color: pal.axis, fontSize: 11 },
        },
        grid: {
          top: spec.y_label || spec.y_unit || spec.y2_label || spec.y2_unit ? 30 : 16,
          left: compact ? 42 : 52,
          right: hasSecondAxis ? (compact ? 42 : 52) : 16,
          bottom: gridBottom,
        },
        xAxis: {
          type: 'category',
          data: view.x,
          axisLine: { lineStyle: { color: pal.grid } },
          axisTick: { show: false },
          axisLabel: {
            color: pal.axis,
            fontSize: 11,
            hideOverlap: true,
          },
        },
        yAxis: yAxisList,
        series: ecSeries,
      },
      true,
    );
    inst.resize();
  }, [ready, spec, view, theme, hasSecondAxis]);

  if (failed) {
    return (
      <div className="cv-chart-empty" data-testid="native-chart-error">
        <span>
          {hasFallbackImages
            ? '图表引擎加载失败，可重试加载或点击右上角「静态图」查看。'
            : '图表引擎加载失败，请检查网络后重试。'}
        </span>
        <button
          type="button"
          className="cv-canvas-btn"
          data-testid="native-chart-retry"
          onClick={() => {
            setFailed(false);
            setRetrySeq((n: number) => n + 1);
          }}
        >
          重试加载
        </button>
      </div>
    );
  }

  return (
    <div
      ref={hostRef}
      className={`cv-chart${standalone ? ' is-standalone' : ''}`}
      data-testid="native-chart-view"
      data-theme={theme}
    >
      {view.kpis?.length ? (
        <dl className="cv-chart-kpis" data-n={Math.min(4, view.kpis.length)}>
          {view.kpis.map((kpi: NativeChartKpi, idx: number) => (
            <div key={`${kpi.label}-${idx}`} className="cv-chart-kpi">
              <dt>{kpi.label}</dt>
              <dd className={`cv-chart-kpi-v tone-${kpi.tone}`}>
                <span>{kpi.value}</span>
                {kpi.unit ? <span className="cv-chart-kpi-u">{kpi.unit}</span> : null}
              </dd>
              {kpi.delta ? <dd className="cv-chart-kpi-d">{kpi.delta}</dd> : null}
            </div>
          ))}
        </dl>
      ) : null}
      <div
        ref={canvasBoxRef}
        className="cv-chart-canvas"
        aria-label={spec.caption}
        role="img"
      />
      <div className="cv-chart-hint">点击任意数据柱或折线点，可在下方摘录或带数据追问</div>
    </div>
  );
};
