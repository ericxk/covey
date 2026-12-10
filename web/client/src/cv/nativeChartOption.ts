/**
 * 原生宽屏数据图（ECharts）的纯 option 构造器（零 React / 零 DOM，供 NativeChartView 与 Node ECharts SSR 单测共用）：
 * - 左右两根数值轴均把各自参考线（lines）纳入上下限计算，与后端 figure_native._axis_bounds 口径一致；
 * - 解决参考线高于/低于数据范围时不画、右轴仅有参考线无数据系列时出现空 0~1 刻度、以及图例隐藏数据系列后参考线消失三类问题。
 */
import type {
  NativeCanvasTone,
  NativeChartRefLine,
  NativeChartSeries,
  NativeChartSpec,
  NativeChartView as ChartViewData,
} from '@shared/api.interface';

export interface ChartPalette {
  colors: string[];
  tone: Record<NativeCanvasTone, string>;
  grid: string;
  axis: string;
  text: string;
  tipBg: string;
  tipLine: string;
}

interface AxisExtent {
  min: number;
  max: number;
}

/** 将正数向上取到整洁的刻度档（1 / 1.5 / 2 / 2.5 / 3 / 4 / 5 / 6 / 8 × 10^n），避免顶刻度出现 575、2.4 这类零头 */
function niceCeil(val: number): number {
  if (!Number.isFinite(val) || val === 0) return 0;
  const sign = val < 0 ? -1 : 1;
  const abs = Math.abs(val);
  const exp = Math.floor(Math.log10(abs));
  const base = 10 ** exp;
  const norm = abs / base;
  const steps = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10];
  const picked = steps.find((s) => s >= norm - 1e-9) ?? 10;
  return Number((sign * picked * base).toPrecision(6));
}

/** 与后端 figure_native._fmt_axis_tick 同口径的紧凑坐标轴刻度格式（不影响 tooltip 精确值） */
export function fmtAxisTick(val: number): string {
  if (!Number.isFinite(val)) return '';
  if (Object.is(val, -0) || val === 0) return '0';
  const sign = val < 0 ? '-' : '';
  const abs = Math.abs(val);
  const compact = (div: number, suffix: string): string => {
    const scaled = abs / div;
    const txt = scaled >= 100 ? String(Math.round(scaled)) : scaled.toFixed(1).replace(/\.0$/, '');
    return `${sign}${txt}${suffix}`;
  };
  if (abs >= 1e12) return compact(1e12, 'T');
  if (abs >= 1e9) return compact(1e9, 'B');
  if (abs >= 1e6) return compact(1e6, 'M');
  if (abs >= 1e4) return compact(1e3, 'K');
  if (Number.isInteger(val)) return String(val);
  return Number(val.toPrecision(4)).toString();
}

function axisMinWithRefs(refVals: number[]): ((extent: AxisExtent) => number | undefined) | undefined {
  if (!refVals.length) return undefined;
  const refMin = Math.min(...refVals);
  const refMax = Math.max(...refVals);
  return (extent: AxisExtent): number | undefined => {
    const hasData = Number.isFinite(extent.min) && Number.isFinite(extent.max);
    if (!hasData) {
      const lo = Math.min(0, refMin);
      const hi = Math.max(0, refMax);
      const span = hi > lo ? hi - lo : Math.abs(lo) || 1;
      return lo < 0 ? -niceCeil(Math.abs(lo - span * 0.15)) : 0;
    }
    if (refMin < extent.min) {
      if (refMin >= 0) return 0;
      const span = Math.max(extent.max, refMax) - refMin || Math.abs(refMin) || 1;
      return -niceCeil(Math.abs(refMin - span * 0.1));
    }
    return undefined;
  };
}

function axisMaxWithRefs(refVals: number[]): ((extent: AxisExtent) => number | undefined) | undefined {
  if (!refVals.length) return undefined;
  const refMin = Math.min(...refVals);
  const refMax = Math.max(...refVals);
  return (extent: AxisExtent): number | undefined => {
    const hasData = Number.isFinite(extent.min) && Number.isFinite(extent.max);
    if (!hasData) {
      const lo = Math.min(0, refMin);
      const hi = Math.max(0, refMax);
      const span = hi > lo ? hi - lo : Math.abs(hi) || 1;
      if (hi > 0) return niceCeil(hi + span * 0.2);
      return hi === 0 && lo < 0 ? 0 : 1;
    }
    if (refMax >= extent.max) {
      const lo = Math.min(0, extent.min, refMin);
      const span = refMax - lo || Math.abs(refMax) || 1;
      const raw = refMax + span * 0.15;
      return raw > 0 ? niceCeil(raw) : raw === 0 ? 0 : -niceCeil(Math.abs(raw));
    }
    return undefined;
  };
}

export function buildNativeChartOption(
  spec: NativeChartSpec,
  view: ChartViewData,
  pal: ChartPalette,
  boxW: number,
): Record<string, unknown> {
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
  const hasLeft: boolean =
    view.series.some((s: NativeChartSeries) => s.y_axis !== 1) || refLinesByAxis0.length > 0;
  const hasSecondAxis: boolean =
    view.series.some((s: NativeChartSeries) => s.y_axis === 1) || refLinesByAxis1.length > 0;

  const buildMarkLine = (lines: NativeChartRefLine[]) => ({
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
  });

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

  // 参考线挂在独立的无图例空系列上，配合坐标轴 min/max 纳入参考线值，切换图例显隐或无右轴数据系列时均能完整绘出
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

  const refVals0 = refLinesByAxis0.map((ln: NativeChartRefLine) => ln.value);
  const refVals1 = refLinesByAxis1.map((ln: NativeChartRefLine) => ln.value);
  const y0Min = axisMinWithRefs(refVals0);
  const y0Max = axisMaxWithRefs(refVals0);
  const y1Min = axisMinWithRefs(refVals1);
  const y1Max = axisMaxWithRefs(refVals1);

  const yAxisList: Record<string, unknown>[] = [
    {
      type: 'value',
      show: hasLeft,
      name: hasLeft ? (spec.y_label || spec.y_unit || '') : '',
      nameTextStyle: { color: pal.axis, fontSize: 11, padding: [0, 0, 0, 4] },
      axisLabel: { color: pal.axis, fontSize: 11, formatter: fmtAxisTick },
      splitLine: { show: hasLeft, lineStyle: { color: pal.grid } },
      ...(y0Min ? { min: y0Min } : {}),
      ...(y0Max ? { max: y0Max } : {}),
    },
    ...(hasSecondAxis
      ? [
          {
            type: 'value',
            name: spec.y2_label || spec.y2_unit || '',
            nameTextStyle: { color: pal.axis, fontSize: 11 },
            axisLabel: { color: pal.axis, fontSize: 11, formatter: fmtAxisTick },
            splitLine: { show: !hasLeft, lineStyle: { color: pal.grid } },
            ...(y1Min ? { min: y1Min } : {}),
            ...(y1Max ? { max: y1Max } : {}),
          },
        ]
      : []),
  ];

  return {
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
      left: hasLeft ? (compact ? 42 : 52) : 16,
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
  };
}
