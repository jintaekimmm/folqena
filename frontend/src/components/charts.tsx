// 사용량·개요 화면의 작은 SVG 차트 모음(외부 차트 패키지 없음).
// - Sparkline: 요약 칸 안의 추이 선(축·마우스 설명 없음, 크기 비교용).
// - StackedBars: 날짜별 쌓기 막대. 막대 위에 마우스를 올리면 그날 계열별 값을 보여 준다.
// - LineChart: 날짜별 선(같은 단위 계열만, 축 하나). 세로 십자선과 그날 값을 보여 준다.
// - BarList: 가로 막대 순위(사용자·모델별).
// 색은 계열(실행 종류 등)마다 고정이며 순위에 따라 바뀌지 않는다. 일부 색은 흰 바탕 대비가 3:1보다 낮아
// 범례와 표(각 화면의 표)를 항상 함께 둔다. 글자 색은 계열 색이 아니라 회색 글자 색을 쓴다.
import {type MouseEvent, type ReactNode, type RefObject, useEffect, useId, useRef, useState} from 'react';

export interface Series {
    key: string;
    label: string;
    color: string;
    values: (number | null)[];
    dashed?: boolean;
}

const PLOT_TOP = 8;
const PLOT_BOTTOM = 22;
const AXIS_LEFT = 40;

// 요소의 실제 폭을 읽고 크기가 바뀌면 다시 읽는다(SVG 좌표를 픽셀에 맞추기 위해).
function useWidth<T extends HTMLElement>(): [RefObject<T | null>, number] {
    const ref = useRef<T>(null);
    const [width, setWidth] = useState(0);

    useEffect(() => {
        const element = ref.current;
        if (!element) {
            return;
        }
        setWidth(element.clientWidth);
        const observer = new ResizeObserver((entries) => {
            setWidth(entries[0].contentRect.width);
        });
        observer.observe(element);
        return () => observer.disconnect();
    }, []);

    return [ref, width];
}

// 최댓값을 1·2·2.5·5·10 배수의 보기 좋은 눈금 끝으로 올린다(0이면 1).
function niceMax(value: number): number {
    if (value <= 0) {
        return 1;
    }
    const power = 10 ** Math.floor(Math.log10(value));
    for (const step of [1, 2, 2.5, 5, 10]) {
        if (value <= step * power) {
            return step * power;
        }
    }
    return 10 * power;
}

// 'YYYY-MM-DD'를 'M/D'로 줄인다.
export function shortDay(day: string): string {
    const [, month, date] = day.split('-');
    return `${Number(month)}/${Number(date)}`;
}

// 축 눈금 글자(천 단위는 k).
function axisLabel(value: number): string {
    if (value >= 1000) {
        return `${Number((value / 1000).toFixed(1))}k`;
    }
    return `${Number(value.toFixed(1))}`;
}

// x축 날짜 중 몇 개만 글자로 보일지 정한다(폭에 맞춰 대략 6~10개).
function labelEvery(count: number, width: number): number {
    const fit = Math.max(2, Math.floor(width / 64));
    return Math.max(1, Math.ceil(count / fit));
}

// 마우스 설명 상자. 차트 위 x 위치에 띄우고 오른쪽 끝에서는 왼쪽으로 붙인다.
function Tooltip({x, width, title, rows}: {x: number; width: number; title: string; rows: {color: string; label: string; value: string; dashed?: boolean}[]}) {
    const alignRight = x > width - 180;
    return (
        <div
            className="pointer-events-none absolute top-0 z-10 min-w-40 rounded-lg bg-slate-950/95 px-3 py-2 text-[12px] text-white shadow-pop"
            style={alignRight ? {right: width - x + 12} : {left: x + 12}}
        >
            <p className="mb-1 font-medium text-slate-300">{title}</p>
            {rows.map((row) => (
                <p key={row.label} className="flex items-center gap-2">
                    <span className={`h-2 w-2 shrink-0 rounded-full ${row.dashed ? 'ring-1 ring-white/60' : ''}`} style={{background: row.color}} />
                    <span className="flex-1 text-slate-200">{row.label}</span>
                    <span className="font-medium tabular-nums">{row.value}</span>
                </p>
            ))}
        </div>
    );
}

// 계열 이름과 색 견본(범례).
export function Legend({items}: {items: {label: string; color: string; dashed?: boolean}[]}) {
    return (
        <ul className="flex flex-wrap gap-x-4 gap-y-1 text-[12px] text-slate-600">
            {items.map((item) => (
                <li key={item.label} className="flex items-center gap-1.5">
                    {item.dashed ? (
                        <svg width="14" height="4" aria-hidden="true"><line x1="0" y1="2" x2="14" y2="2" stroke={item.color} strokeWidth="2" strokeDasharray="3 2" /></svg>
                    ) : (
                        <span className="h-2.5 w-2.5 rounded-[3px]" style={{background: item.color}} />
                    )}
                    {item.label}
                </li>
            ))}
        </ul>
    );
}

// 가로 눈금선과 왼쪽 축 글자.
function Grid({width, height, max, format}: {width: number; height: number; max: number; format: (value: number) => string}) {
    const plotHeight = height - PLOT_TOP - PLOT_BOTTOM;
    const ticks = [0, 0.5, 1];
    return (
        <g>
            {ticks.map((ratio) => {
                const y = PLOT_TOP + plotHeight * (1 - ratio);
                return (
                    <g key={ratio}>
                        <line x1={AXIS_LEFT} x2={width} y1={y} y2={y} stroke="rgb(15 23 42 / .07)" strokeDasharray={ratio === 0 ? undefined : '3 3'} />
                        <text x={AXIS_LEFT - 8} y={y + 3.5} textAnchor="end" className="fill-slate-400 text-[10.5px] tabular-nums">{format(max * ratio)}</text>
                    </g>
                );
            })}
        </g>
    );
}

// 아래쪽 날짜 글자.
function DayAxis({days, width, height, xOf}: {days: string[]; width: number; height: number; xOf: (index: number) => number}) {
    const every = labelEvery(days.length, width);
    return (
        <g>
            {days.map((day, index) => {
                const isLast = index === days.length - 1;
                if (index % every !== 0 && !isLast) {
                    return null;
                }
                if (!isLast && days.length - 1 - index < every / 2) {
                    return null;
                }
                const anchor = isLast && xOf(index) > width - 24 ? 'end' : 'middle';
                const x = anchor === 'end' ? width - 2 : xOf(index);
                return (
                    <text key={day} x={x} y={height - 6} textAnchor={anchor} className="fill-slate-400 text-[10.5px] tabular-nums">
                        {shortDay(day)}
                    </text>
                );
            })}
        </g>
    );
}

// 날짜별 쌓기 막대. 값이 없는 날은 0이다. 막대 끝은 둥글고 조각 사이에 흰 틈을 둔다.
export function StackedBars({days, series, height = 220, format = axisLabel, label}: {
    days: string[];
    series: Series[];
    height?: number;
    format?: (value: number) => string;
    label: string;
}) {
    const [ref, width] = useWidth<HTMLDivElement>();
    const [hover, setHover] = useState<number | null>(null);

    const totals = days.map((_, index) => series.reduce((sum, item) => sum + (item.values[index] ?? 0), 0));
    const max = niceMax(Math.max(0, ...totals));
    const plotWidth = Math.max(0, width - AXIS_LEFT);
    const plotHeight = height - PLOT_TOP - PLOT_BOTTOM;
    const slot = days.length > 0 ? plotWidth / days.length : 0;
    const barWidth = Math.max(2, Math.min(28, slot * 0.62));

    // index번째 날짜 칸의 가운데 x.
    function xOf(index: number): number {
        return AXIS_LEFT + slot * index + slot / 2;
    }

    // 값을 막대 높이(px)로 바꾼다.
    function heightOf(value: number): number {
        return (value / max) * plotHeight;
    }

    return (
        <div ref={ref} className="relative" onMouseLeave={() => setHover(null)}>
            {width > 0 && (
                <svg width={width} height={height} role="img" aria-label={label}>
                    <Grid width={width} height={height} max={max} format={format} />
                    {hover !== null && <rect x={xOf(hover) - slot / 2} y={PLOT_TOP} width={slot} height={plotHeight} fill="rgb(15 23 42 / .04)" rx={4} />}
                    {days.map((day, index) => {
                        let top = PLOT_TOP + plotHeight;
                        const visible = series.filter((item) => (item.values[index] ?? 0) > 0);
                        return (
                            <g key={day}>
                                {visible.map((item, order) => {
                                    const segment = heightOf(item.values[index] ?? 0);
                                    top -= segment;
                                    const isTop = order === visible.length - 1;
                                    const gap = order > 0 ? 1 : 0;
                                    return (
                                        <rect
                                            key={item.key}
                                            x={xOf(index) - barWidth / 2}
                                            y={top + gap}
                                            width={barWidth}
                                            height={Math.max(0, segment - gap)}
                                            rx={isTop ? Math.min(4, barWidth / 2) : 0}
                                            fill={item.color}
                                        />
                                    );
                                })}
                                <rect
                                    x={xOf(index) - slot / 2}
                                    y={PLOT_TOP}
                                    width={slot}
                                    height={plotHeight}
                                    fill="transparent"
                                    onMouseEnter={() => setHover(index)}
                                />
                            </g>
                        );
                    })}
                    <DayAxis days={days} width={width} height={height} xOf={xOf} />
                </svg>
            )}
            {hover !== null && (
                <Tooltip
                    x={xOf(hover)}
                    width={width}
                    title={`${days[hover]} · 합계 ${format(totals[hover])}`}
                    rows={series.map((item) => ({color: item.color, label: item.label, value: format(item.values[hover] ?? 0)}))}
                />
            )}
        </div>
    );
}

// 날짜별 선. 값이 없는(null) 날은 선을 끊고 점을 찍지 않는다.
export function LineChart({days, series, height = 220, format = axisLabel, label}: {
    days: string[];
    series: Series[];
    height?: number;
    format?: (value: number) => string;
    label: string;
}) {
    const [ref, width] = useWidth<HTMLDivElement>();
    const [hover, setHover] = useState<number | null>(null);

    const all = series.flatMap((item) => item.values.filter((value): value is number => value !== null));
    const max = niceMax(Math.max(0, ...all));
    const plotWidth = Math.max(0, width - AXIS_LEFT - 8);
    const plotHeight = height - PLOT_TOP - PLOT_BOTTOM;
    const step = days.length > 1 ? plotWidth / (days.length - 1) : 0;

    // index번째 날짜의 x.
    function xOf(index: number): number {
        return days.length > 1 ? AXIS_LEFT + step * index : AXIS_LEFT + plotWidth / 2;
    }

    // 값의 y.
    function yOf(value: number): number {
        return PLOT_TOP + plotHeight * (1 - value / max);
    }

    // 값이 이어진 구간마다 path 명령을 만든다.
    function pathOf(values: (number | null)[]): string {
        let path = '';
        let drawing = false;
        values.forEach((value, index) => {
            if (value === null) {
                drawing = false;
                return;
            }
            path += `${drawing ? 'L' : 'M'}${xOf(index).toFixed(1)},${yOf(value).toFixed(1)}`;
            drawing = true;
        });
        return path;
    }

    // 마우스 x에서 가장 가까운 날짜를 고른다.
    function handleMove(event: MouseEvent<SVGRectElement>) {
        const box = event.currentTarget.getBoundingClientRect();
        const x = event.clientX - box.left;
        const index = step > 0 ? Math.round(x / step) : 0;
        setHover(Math.max(0, Math.min(days.length - 1, index)));
    }

    return (
        <div ref={ref} className="relative" onMouseLeave={() => setHover(null)}>
            {width > 0 && (
                <svg width={width} height={height} role="img" aria-label={label}>
                    <Grid width={width} height={height} max={max} format={format} />
                    {hover !== null && <line x1={xOf(hover)} x2={xOf(hover)} y1={PLOT_TOP} y2={PLOT_TOP + plotHeight} stroke="rgb(15 23 42 / .25)" />}
                    {series.map((item) => (
                        <path key={item.key} d={pathOf(item.values)} fill="none" stroke={item.color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" strokeDasharray={item.dashed ? '5 4' : undefined} />
                    ))}
                    {series.map((item) =>
                        item.values.map((value, index) => {
                            const lonely = value !== null && (item.values[index - 1] ?? null) === null && (item.values[index + 1] ?? null) === null;
                            const show = value !== null && (hover === index || lonely);
                            if (!show) {
                                return null;
                            }
                            return <circle key={`${item.key}-${index}`} cx={xOf(index)} cy={yOf(value)} r={4} fill={item.color} stroke="white" strokeWidth={2} />;
                        }),
                    )}
                    <DayAxis days={days} width={width} height={height} xOf={xOf} />
                    <rect x={AXIS_LEFT} y={PLOT_TOP} width={plotWidth} height={plotHeight} fill="transparent" onMouseMove={handleMove} />
                </svg>
            )}
            {hover !== null && (
                <Tooltip
                    x={xOf(hover)}
                    width={width}
                    title={days[hover]}
                    rows={series.map((item) => {
                        const value = item.values[hover];
                        return {color: item.color, label: item.label, value: value === null ? '실행 없음' : format(value), dashed: item.dashed};
                    })}
                />
            )}
        </div>
    );
}

// 요약 칸 안의 작은 추이 선과 옅은 면. 값이 하나 이하면 그리지 않는다.
export function Sparkline({values, color = '#5b5bd6', height = 36}: {values: number[]; color?: string; height?: number}) {
    const [ref, width] = useWidth<HTMLDivElement>();
    const max = Math.max(1, ...values);
    const step = values.length > 1 ? width / (values.length - 1) : 0;
    const points = values.map((value, index) => `${(index * step).toFixed(1)},${(2 + (height - 4) * (1 - value / max)).toFixed(1)}`);
    const gradient = `spark-${useId().replace(/:/g, '')}`;

    return (
        <div ref={ref} aria-hidden="true">
            {width > 0 && values.length > 1 && (
                <svg width={width} height={height}>
                    <defs>
                        <linearGradient id={gradient} x1="0" y1="0" x2="0" y2="1">
                            <stop offset="0" stopColor={color} stopOpacity=".18" />
                            <stop offset="1" stopColor={color} stopOpacity="0" />
                        </linearGradient>
                    </defs>
                    <path d={`M0,${height} L${points.join(' L')} L${width},${height} Z`} fill={`url(#${gradient})`} />
                    <path d={`M${points.join(' L')}`} fill="none" stroke={color} strokeWidth={1.75} strokeLinejoin="round" />
                </svg>
            )}
        </div>
    );
}

// 가로 막대 순위. 막대 길이는 가장 큰 값 대비 비율이다.
export function BarList({rows, color = '#2a78d6', empty}: {
    rows: {key: string; label: ReactNode; value: number; display: string; sub?: string}[];
    color?: string;
    empty: string;
}) {
    if (rows.length === 0) {
        return <p className="py-6 text-center text-[13px] text-slate-400">{empty}</p>;
    }
    const max = Math.max(1, ...rows.map((row) => row.value));
    return (
        <ul className="space-y-2.5">
            {rows.map((row) => (
                <li key={row.key}>
                    <div className="mb-1 flex items-baseline justify-between gap-3 text-[13px]">
                        <span className="min-w-0 truncate text-slate-700">{row.label}</span>
                        <span className="shrink-0 text-slate-900 tabular-nums">
                            {row.display}
                            {row.sub && <span className="ml-1.5 text-[11.5px] text-slate-400">{row.sub}</span>}
                        </span>
                    </div>
                    <div className="h-1.5 rounded-full bg-slate-100">
                        <div className="h-1.5 rounded-full" style={{width: `${Math.max(2, (row.value / max) * 100)}%`, background: color}} />
                    </div>
                </li>
            ))}
        </ul>
    );
}
