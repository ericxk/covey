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

export interface NativeChartViewProps {
  spec: NativeChartSpec;
  view: ChartViewData;
  theme: 'light' | 'dark';
  standalone: boolean;
  selectedId: string | null;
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

function readPalette(el: HTMLElement): ChartPalette {
  const cs = window.getComputedStyle(el);
  const pick = (name: string, fallback: string): string => cs.getPropertyValue(name).trim() || fallback;
  const c1 = pick('--cv-chart-1', '#1F54C7');
  const c2 = pick('--cv-chart-2', '#147548');
  const c3 = pick('--cv-chart-3', '#C25E00');
  const c4 = pick('--cv-chart-4', '#B82626');
  const c5 = pick('--cv-chart-5', '#5E47C2');
  const c6 = pick('--cv-chart-6', '#64748B');
  return {
    colors: [c1, c2, c3, c4, c5, c6],
    tone: {
      neutral: c6,
      blue: c1,
      ok: c2,
      warn: c3,
      red: c4,
    },
    grid: pick('--cv-chart-grid', 'rgba(28, 27, 24, 0.09)'),
    axis: pick('--cv-chart-axis', '#5B574E'),
    text: pick('--t1', '#1C1B18'),
    tipBg: pick('--cv-chart-tip-bg', '#FFFFFF'),
    tipLine: pick('--cv-chart-tip-line', 'rgba(28, 27, 24, 0.16)'),
  };
}

function fmtNum(val: number | null): string {
  if (val === null || !Number.isFinite(val)) return '—';
  if (Number.isInteger(val)) return val.toLocaleString('en-US');
  return val.toLocaleString('en-US', { maximumFractionDigits: 2 });
}

import type { EChartsInstance } from './echartsRuntime';

let echartsLoader: Promise<typeof import('./echartsRuntime')> | null = null;

function loadECharts(): Promise<typeof import('./echartsRuntime')> {
  if (!echartsLoader) {
    echartsLoader = import('./echartsRuntime');
  }
  return echartsLoader;
}

export const NativeChartView: React.FC<NativeChartViewProps> = ({
  spec,
  view,
  theme,
  standalone,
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
            const shown = `${fmtNum(val)}${unit ? ` ${unit}` : ''}`;
            meta.push({ k: s.name, v: shown });
            parts.push(`${s.name} ${shown}`);
          }
          onSelectRef.current({
            id: `pt-${idx}`,
            label: `${curSpec.x_label ? `${curSpec.x_label} ` : ''}${xLabel}`,
            detail: parts.join(' · '),
            meta: meta.slice(0, 6),
          });
        });
        if (typeof ResizeObserver !== 'undefined') {
          ro = new ResizeObserver(() => {
            chartRef.current?.resize();
          });
          ro.observe(canvasBoxRef.current);
        }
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
  }, [onError]);

  // 数据、档位或深浅主题变化时就地刷新 ECharts option，避免闪烁和重建
  useEffect(() => {
    const inst = chartRef.current;
    const host = hostRef.current;
    if (!ready || !inst || !host) return;
    const pal = readPalette(host);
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

    let attachedAxis0 = false;
    let attachedAxis1 = false;

    const ecSeries = view.series.map((s: NativeChartSeries, idx: number) => {
      const color = s.tone && s.tone !== 'neutral' ? pal.tone[s.tone] : pal.colors[idx % pal.colors.length];
      const axisIndex = s.y_axis === 1 ? 1 : 0;
      let markLine: ReturnType<typeof buildMarkLine>;
      if (axisIndex === 0 && !attachedAxis0 && refLinesByAxis0.length) {
        markLine = buildMarkLine(refLinesByAxis0);
        attachedAxis0 = true;
      } else if (axisIndex === 1 && !attachedAxis1 && refLinesByAxis1.length) {
        markLine = buildMarkLine(refLinesByAxis1);
        attachedAxis1 = true;
      }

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
          ...(markLine ? { markLine } : {}),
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
          ...(markLine ? { markLine } : {}),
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
        ...(markLine ? { markLine } : {}),
      };
    });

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
          bottom: 2,
          left: 'center',
          itemWidth: 10,
          itemHeight: 8,
          itemGap: compact ? 10 : 14,
          padding: [2, 4, 2, 4],
          textStyle: { color: pal.axis, fontSize: 11 },
        },
        grid: {
          top: spec.y_label || spec.y_unit || spec.y2_label ? 30 : 16,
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
        图表引擎加载失败，可点击右上角「静态图」查看同步版图片。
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
