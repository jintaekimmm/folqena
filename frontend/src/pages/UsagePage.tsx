// 사용량 화면(프로젝트 관리자). 고른 기간(UTC 날짜 기준)의 사용량을 바로 앞 같은 길이 기간과 비교해 보여 준다.
// - 요약 칸: 실행·실패율·모델 호출·토큰, 앞 기간 대비 변화, 일별 추이 선.
// - 일별 실행(종류별 쌓기 막대), 종류별 응답 시간 추이(중앙값·95%), 사용자별 실행, 모델별 토큰.
// - 표: 실행 종류·모델 호출·최근 실행(차트와 같은 값을 글자로 확인).
// 토큰·비용을 관측하지 못한 호출은 0으로 세지 않고 "미확인"으로 따로 보여 준다. 추정 비용은 실제 지출이 아니다.
import {type ReactNode, useEffect, useMemo, useState} from 'react';

import {explain, getJson} from '../api';
import {BarList, Legend, LineChart, type Series, Sparkline, StackedBars} from '../components/charts';
import {BoltIcon, ChipIcon, SparkIcon, TrendDownIcon, TrendUpIcon, WarningIcon} from '../components/icons';
import {Avatar, Card, EmptyState, Loading, Notice, Td, Th, compactSelectClass, formatTime} from '../components/ui';
import type {UsageResponse} from '../types';
import {useProject} from './ProjectLayout';

// 실행 종류별 이름과 고정 색(차트 색 검사기를 통과한 순서). 색은 종류를 따라가고 순위로 바뀌지 않는다.
const KINDS: {kind: string; label: string; color: string}[] = [
    {kind: 'chat', label: '채팅', color: '#2a78d6'},
    {kind: 'answer', label: '답변', color: '#eb6834'},
    {kind: 'search', label: '검색', color: '#1baf7a'},
    {kind: 'keywords', label: '연관 키워드', color: '#eda100'},
    {kind: 'keyword_suggestions', label: 'LLM 제안', color: '#e87ba4'},
];
const OTHER_COLOR = '#8c8b85';
const PERIODS = [
    {days: 1, label: '오늘'},
    {days: 7, label: '7일'},
    {days: 30, label: '30일'},
    {days: 90, label: '90일'},
];

// 종류 이름을 화면 이름으로 바꾼다.
function kindLabel(kind: string): string {
    return KINDS.find((item) => item.kind === kind)?.label ?? kind;
}

// 종류의 고정 색을 읽는다. 모르는 종류는 회색이다.
function kindColor(kind: string): string {
    return KINDS.find((item) => item.kind === kind)?.color ?? OTHER_COLOR;
}

// 숫자를 천 단위 구분으로, 모르는 값(null)은 "미확인"으로 보여 준다.
function count(value: number | null): string {
    return value === null ? '미확인' : value.toLocaleString('ko-KR');
}

// 큰 수를 짧게(1.2만·3.4천) 보여 준다.
function compact(value: number): string {
    return new Intl.NumberFormat('ko-KR', {notation: 'compact', maximumFractionDigits: 1}).format(value);
}

// 밀리초를 초 단위 글자로 바꾼다.
function seconds(ms: number): string {
    return `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)}초`;
}

// 기간 시작일부터 days일의 'YYYY-MM-DD' 목록을 만든다(UTC).
function periodDays(since: string, days: number): string[] {
    const start = new Date(since);
    const list: string[] = [];
    for (let offset = 0; offset < days; offset += 1) {
        const day = new Date(start.getTime() + offset * 86400000);
        list.push(day.toISOString().slice(0, 10));
    }
    return list;
}

interface Change {
    text: string;
    direction: 'up' | 'down' | 'flat';
}

// 앞 기간 대비 변화율을 만든다. 앞 기간이 0이면 비율 대신 "앞 기간 0"이다.
function percentChange(current: number, previous: number): Change {
    if (previous === 0) {
        return current === 0 ? {text: '변화 없음', direction: 'flat'} : {text: '앞 기간 0', direction: 'up'};
    }
    const ratio = ((current - previous) / previous) * 100;
    if (Math.abs(ratio) < 0.5) {
        return {text: '변화 없음', direction: 'flat'};
    }
    return {text: `${ratio > 0 ? '+' : ''}${ratio.toFixed(0)}%`, direction: ratio > 0 ? 'up' : 'down'};
}

// 비율의 차이(%p)를 만든다.
function pointChange(current: number, previous: number): Change {
    const difference = current - previous;
    if (Math.abs(difference) < 0.05) {
        return {text: '변화 없음', direction: 'flat'};
    }
    return {text: `${difference > 0 ? '+' : ''}${difference.toFixed(1)}%p`, direction: difference > 0 ? 'up' : 'down'};
}

// 실패율(%)을 구한다. 실행이 없으면 0이다.
function failureRate(failed: number, runs: number): number {
    return runs === 0 ? 0 : (failed / runs) * 100;
}

// 변화 표시 알약. upIsGood이 거짓이면(실패율 등) 증가를 빨강으로 보인다.
function ChangePill({change, upIsGood = true}: {change: Change; upIsGood?: boolean}) {
    if (change.direction === 'flat') {
        return <span className="rounded-md bg-slate-100 px-1.5 py-0.5 text-[11.5px] font-medium text-slate-500">{change.text}</span>;
    }
    const good = (change.direction === 'up') === upIsGood;
    const tone = good ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-700';
    const Arrow = change.direction === 'up' ? TrendUpIcon : TrendDownIcon;
    return (
        <span className={`inline-flex items-center gap-0.5 rounded-md px-1.5 py-0.5 text-[11.5px] font-medium tabular-nums ${tone}`}>
            <Arrow size={12} weight="bold" />
            {change.text}
        </span>
    );
}

// 요약 칸: 아이콘·이름·값·변화·추이 선·보조 설명.
function StatTile({icon, label, value, change, upIsGood, trend, hint}: {
    icon: ReactNode;
    label: string;
    value: string;
    change: Change;
    upIsGood?: boolean;
    trend: number[];
    hint: string;
}) {
    return (
        <div className="flex flex-col rounded-lg bg-white p-4 shadow-card">
            <div className="flex items-center gap-2 text-[12.5px] font-medium text-slate-500">
                <span className="flex h-6 w-6 items-center justify-center rounded-md bg-slate-100 text-slate-500">{icon}</span>
                {label}
            </div>
            <div className="mt-3 flex items-end justify-between gap-2">
                <p className="text-[26px] leading-none font-semibold tracking-tight text-slate-950 tabular-nums">{value}</p>
                <ChangePill change={change} upIsGood={upIsGood} />
            </div>
            <div className="mt-3">
                <Sparkline values={trend} />
            </div>
            <p className="mt-1.5 text-[11.5px] text-slate-400">{hint}</p>
        </div>
    );
}

// 기간 고르기(알약 모양 버튼 묶음).
function PeriodPicker({days, onChange}: {days: number; onChange: (days: number) => void}) {
    return (
        <div role="group" aria-label="기간" className="inline-flex rounded-lg bg-slate-100 p-0.5">
            {PERIODS.map((period) => {
                const selected = period.days === days;
                return (
                    <button
                        key={period.days}
                        type="button"
                        aria-pressed={selected}
                        onClick={() => onChange(period.days)}
                        className={`rounded-md px-3 py-1 text-[13px] font-medium transition ${selected ? 'bg-white text-slate-950 shadow-card' : 'text-slate-500 hover:text-slate-800'}`}
                    >
                        {period.label}
                    </button>
                );
            })}
        </div>
    );
}

// 실행 종류 행을 고정 종류 순서(차트 범례와 같은 순서)로 정렬한 새 배열을 만든다. 모르는 종류는 뒤에 둔다.
function sortByKind<T extends {kind: string}>(rows: T[]): T[] {
    // 종류의 범례 순서 번호. 모르는 종류는 맨 뒤 번호를 준다.
    const order = (kind: string) => {
        const index = KINDS.findIndex((item) => item.kind === kind);
        return index < 0 ? KINDS.length : index;
    };
    return [...rows].sort((left, right) => order(left.kind) - order(right.kind) || left.kind.localeCompare(right.kind));
}

// 종류 색 견본과 이름.
function KindName({kind}: {kind: string}) {
    return (
        <span className="flex items-center gap-2">
            <span className="h-2.5 w-2.5 rounded-[3px]" style={{background: kindColor(kind)}} />
            {kindLabel(kind)}
        </span>
    );
}

// 고른 기간의 프로젝트 사용량을 차트와 표로 보여 준다.
export default function UsagePage() {
    const project = useProject();
    const [days, setDays] = useState(30);
    const [usage, setUsage] = useState<UsageResponse | null>(null);
    const [error, setError] = useState('');
    const [latencyKind, setLatencyKind] = useState('');

    useEffect(() => {
        let current = true;
        setError('');

        // 고른 기간의 사용량을 읽는다.
        async function load() {
            try {
                const loaded = await getJson<UsageResponse>(`/api/projects/${project.id}/usage?days=${days}`);
                if (current) {
                    setUsage(loaded);
                }
            } catch (failure) {
                if (current) {
                    setError(explain(failure));
                }
            }
        }

        load();
        return () => {
            current = false;
        };
    }, [project.id, days]);

    const view = useMemo(() => (usage ? buildView(usage) : null), [usage]);

    // 응답 시간 차트의 종류: 고른 것이 없거나 이 기간에 없으면 채팅·답변 순으로 있는 것을 쓴다.
    const chosenKind = view && view.kinds.includes(latencyKind) ? latencyKind : (view?.defaultLatencyKind ?? '');
    const hasData = usage !== null && (usage.totals.runs > 0 || usage.previous.runs > 0);

    return (
        <div className="space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <p className="text-[13px] text-slate-500">날짜는 UTC 기준입니다. 변화는 바로 앞 같은 길이 기간과 비교합니다.</p>
                <PeriodPicker days={days} onChange={setDays} />
            </div>
            <Notice kind="error">{error}</Notice>
            {!usage && !error && <Loading>사용량을 불러오는 중입니다.</Loading>}

            {usage && !hasData && (
                <Card>
                    <EmptyState icon={<BoltIcon size={22} weight="duotone" />} title="이 기간에 기록된 실행이 없습니다">
                        채팅·검색·연관 키워드를 쓰면 실행과 모델 호출이 여기에 쌓입니다.
                    </EmptyState>
                </Card>
            )}

            {usage && view && hasData && (
                <>
                    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                        <StatTile
                            icon={<BoltIcon size={14} weight="fill" />}
                            label="실행"
                            value={usage.totals.runs.toLocaleString('ko-KR')}
                            change={percentChange(usage.totals.runs, usage.previous.runs)}
                            trend={view.dailyRuns}
                            hint={`앞 기간 ${usage.previous.runs.toLocaleString('ko-KR')}회`}
                        />
                        <StatTile
                            icon={<WarningIcon size={14} weight="fill" />}
                            label="실패율"
                            value={`${failureRate(usage.totals.failed, usage.totals.runs).toFixed(1)}%`}
                            change={pointChange(failureRate(usage.totals.failed, usage.totals.runs), failureRate(usage.previous.failed, usage.previous.runs))}
                            upIsGood={false}
                            trend={view.dailyFailures}
                            hint={`실패 ${usage.totals.failed.toLocaleString('ko-KR')}회 · 선은 일별 실패 수`}
                        />
                        <StatTile
                            icon={<ChipIcon size={14} weight="fill" />}
                            label="모델 호출"
                            value={usage.totals.model_calls.toLocaleString('ko-KR')}
                            change={percentChange(usage.totals.model_calls, usage.previous.model_calls)}
                            trend={view.dailyCalls}
                            hint={`재시도·실패 포함 · 앞 기간 ${usage.previous.model_calls.toLocaleString('ko-KR')}회`}
                        />
                        <StatTile
                            icon={<SparkIcon size={14} weight="fill" />}
                            label="토큰(입력+출력)"
                            value={usage.totals.tokens === null ? '미확인' : compact(usage.totals.tokens)}
                            change={percentChange(usage.totals.tokens ?? 0, usage.previous.tokens ?? 0)}
                            trend={view.dailyTokens}
                            hint={usage.totals.unknown_token_calls > 0 ? `토큰 미확인 호출 ${usage.totals.unknown_token_calls}회는 빠짐` : '관측한 토큰 합'}
                        />
                    </div>

                    <div className="grid gap-4 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
                        <Card title="일별 실행" description="종류별로 쌓았습니다. 막대에 마우스를 올리면 그날 값을 봅니다.">
                            <div className="space-y-3">
                                <Legend items={view.kindSeries.map((item) => ({label: item.label, color: item.color}))} />
                                <StackedBars days={view.days} series={view.kindSeries} label="일별 실행 수(종류별)" format={(value) => compact(value)} />
                            </div>
                        </Card>
                        <Card
                            title="응답 시간 추이"
                            description="실행 하나가 끝날 때까지 걸린 시간"
                            actions={
                                view.kinds.length > 0 && (
                                    <select aria-label="응답 시간 종류" value={chosenKind} onChange={(event) => setLatencyKind(event.target.value)} className={compactSelectClass}>
                                        {view.kinds.map((kind) => (
                                            <option key={kind} value={kind}>{kindLabel(kind)}</option>
                                        ))}
                                    </select>
                                )
                            }
                        >
                            <div className="space-y-3">
                                <Legend
                                    items={[
                                        {label: '95% (느린 쪽)', color: '#184f95'},
                                        {label: '중앙값', color: '#6da7ec', dashed: true},
                                    ]}
                                />
                                <LineChart
                                    days={view.days}
                                    series={latencySeries(usage, view.days, chosenKind)}
                                    label={`${kindLabel(chosenKind)} 응답 시간 추이`}
                                    format={(value) => seconds(value)}
                                />
                            </div>
                        </Card>
                    </div>

                    <div className="grid gap-4 lg:grid-cols-2">
                        <Card title="사용자별 실행" description="누가 얼마나 쓰는지(실행 많은 순, 상위 8명)">
                            <BarList
                                empty="이 기간 실행이 없습니다."
                                rows={usage.users.slice(0, 8).map((row) => ({
                                    key: row.user_id ?? 'none',
                                    label: (
                                        <span className="flex items-center gap-2">
                                            <Avatar name={row.display_name ?? '?'} size="xs" />
                                            {row.display_name ?? '사용자 없음(관리 명령·지워진 계정)'}
                                        </span>
                                    ),
                                    value: row.runs,
                                    display: `${row.runs.toLocaleString('ko-KR')}회`,
                                    sub: row.failed > 0 ? `실패 ${row.failed}` : `토큰 ${row.tokens === null ? '-' : compact(row.tokens)}`,
                                }))}
                            />
                        </Card>
                        <Card title="모델별 토큰" description="관측한 입력+출력 토큰 합(많은 순)">
                            <BarList empty="이 기간 모델 호출이 없습니다." rows={modelRows(usage)} />
                        </Card>
                    </div>

                    <div className="grid gap-4 xl:grid-cols-2">
                        <Card padded={false} title="실행 종류">
                            <div className="overflow-x-auto">
                                <table className="w-full min-w-[28rem]">
                                    <thead><tr><Th>종류</Th><Th className="text-right">실행</Th><Th className="text-right">실패</Th><Th className="text-right">중앙값</Th><Th className="text-right">95%</Th></tr></thead>
                                    <tbody>
                                        {sortByKind(usage.runs).map((row) => (
                                            <tr key={row.kind}>
                                                <Td><KindName kind={row.kind} /></Td>
                                                <Td className="text-right tabular-nums">{row.runs.toLocaleString('ko-KR')}</Td>
                                                <Td className={`text-right tabular-nums ${row.failed > 0 ? 'text-red-700' : ''}`}>{row.failed}</Td>
                                                <Td className="text-right tabular-nums">{seconds(row.p50_ms)}</Td>
                                                <Td className="text-right tabular-nums">{seconds(row.p95_ms)}</Td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        </Card>
                        <Card padded={false} title="모델 호출" description="추정 비용은 Gateway 단가 기준이며 실제 지출이 아닙니다.">
                            <div className="overflow-x-auto">
                                <table className="w-full min-w-[34rem]">
                                    <thead><tr><Th>모델</Th><Th className="text-right">호출</Th><Th className="text-right">입력 토큰</Th><Th className="text-right">출력 토큰</Th><Th className="text-right">추정 비용</Th></tr></thead>
                                    <tbody>
                                        {usage.models.map((row) => (
                                            <tr key={row.model}>
                                                <Td className="font-mono text-[12px]">{row.model}</Td>
                                                <Td className="text-right tabular-nums">
                                                    {row.calls.toLocaleString('ko-KR')}
                                                    {row.failed > 0 && <span className="ml-1 text-red-700">(실패 {row.failed})</span>}
                                                </Td>
                                                <Td className="text-right tabular-nums">{count(row.prompt_tokens)}</Td>
                                                <Td className="text-right tabular-nums">{count(row.completion_tokens)}</Td>
                                                <Td className="text-right tabular-nums">{row.estimated_cost_usd === null ? '미확인' : `$${Number(row.estimated_cost_usd).toFixed(4)}`}</Td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        </Card>
                    </div>

                    <Card padded={false} title="최근 실행" description="기간과 상관없이 최근 20건">
                        <div className="overflow-x-auto">
                            <table className="w-full min-w-[44rem]">
                                <thead><tr><Th>시각</Th><Th>사용자</Th><Th>종류</Th><Th>결과</Th><Th className="text-right">모델 호출</Th><Th className="text-right">토큰</Th><Th className="text-right">소요</Th></tr></thead>
                                <tbody>
                                    {usage.recent.map((row) => (
                                        <tr key={row.id}>
                                            <Td className="whitespace-nowrap text-slate-500 tabular-nums">{formatTime(row.started_at)}</Td>
                                            <Td className="whitespace-nowrap">{row.user_display_name ?? <span className="text-slate-400">-</span>}</Td>
                                            <Td><KindName kind={row.kind} /></Td>
                                            <Td>
                                                {row.status === 'failed' ? (
                                                    <span className="inline-flex items-center gap-1 text-red-700">
                                                        <WarningIcon size={13} weight="fill" />
                                                        실패
                                                        <span className="font-mono text-[11.5px]">{row.error_code ?? ''}</span>
                                                    </span>
                                                ) : (
                                                    <span className="text-emerald-700">성공</span>
                                                )}
                                            </Td>
                                            <Td className="text-right tabular-nums">{row.model_calls}</Td>
                                            <Td className="text-right tabular-nums">{count(row.tokens)}</Td>
                                            <Td className="text-right tabular-nums">{seconds(row.elapsed_ms)}</Td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    </Card>
                </>
            )}
        </div>
    );
}

interface UsageView {
    days: string[];
    kinds: string[];
    defaultLatencyKind: string;
    kindSeries: Series[];
    dailyRuns: number[];
    dailyFailures: number[];
    dailyCalls: number[];
    dailyTokens: number[];
}

// 응답을 차트가 쓰는 날짜별 배열로 바꾼다. 실행이 없는 날은 0으로 채운다.
function buildView(usage: UsageResponse): UsageView {
    const days = periodDays(usage.since, usage.days);
    const byDay = new Map(usage.daily.map((row) => [row.day, row]));

    const present = new Set(usage.daily_kinds.map((row) => row.kind));
    const known = KINDS.map((item) => item.kind).filter((kind) => present.has(kind));
    const unknown = [...present].filter((kind) => !KINDS.some((item) => item.kind === kind)).sort();
    const kinds = [...known, ...unknown];

    const kindSeries = kinds.map((kind) => {
        const runsByDay = new Map(usage.daily_kinds.filter((row) => row.kind === kind).map((row) => [row.day, row.runs]));
        return {key: kind, label: kindLabel(kind), color: kindColor(kind), values: days.map((day) => runsByDay.get(day) ?? 0)};
    });

    const preferred = ['chat', 'answer'].find((kind) => present.has(kind));

    return {
        days,
        kinds,
        defaultLatencyKind: preferred ?? kinds[0] ?? '',
        kindSeries,
        dailyRuns: days.map((day) => byDay.get(day)?.runs ?? 0),
        dailyFailures: days.map((day) => byDay.get(day)?.failed ?? 0),
        dailyCalls: days.map((day) => byDay.get(day)?.model_calls ?? 0),
        dailyTokens: days.map((day) => byDay.get(day)?.tokens ?? 0),
    };
}

// 고른 종류의 날짜별 응답 시간(95%·중앙값) 두 계열을 만든다. 실행이 없는 날은 null(선 끊김)이다.
function latencySeries(usage: UsageResponse, days: string[], kind: string): Series[] {
    const rows = new Map(usage.daily_kinds.filter((row) => row.kind === kind).map((row) => [row.day, row]));
    return [
        {key: 'p95', label: '95%', color: '#184f95', values: days.map((day) => rows.get(day)?.p95_ms ?? null)},
        {key: 'p50', label: '중앙값', color: '#6da7ec', values: days.map((day) => rows.get(day)?.p50_ms ?? null), dashed: true},
    ];
}

// 모델별 토큰 막대 행을 토큰 많은 순으로 만든다(상위 8개).
function modelRows(usage: UsageResponse) {
    const withTokens = usage.models.map((row) => ({row, tokens: (row.prompt_tokens ?? 0) + (row.completion_tokens ?? 0)}));
    withTokens.sort((left, right) => right.tokens - left.tokens);

    return withTokens.slice(0, 8).map(({row, tokens}) => {
        const unknown = row.prompt_tokens === null && row.completion_tokens === null;
        return {
            key: row.model,
            label: <span className="font-mono text-[12px]">{row.model}</span>,
            value: tokens,
            display: unknown ? '미확인' : compact(tokens),
            sub: `${row.calls.toLocaleString('ko-KR')}회 · 중앙 ${seconds(row.p50_ms)}`,
        };
    });
}
