// 시스템 상태 화면(시스템 관리자): worker 응답, 문서 분석·검색 색인 작업의 대기·실패, 검색 엔진 디스크를 본다.
// GET /api/admin/system-status를 열 때와 1분마다, 새로 고침 버튼을 누를 때 읽는다. 값을 바꾸지 않는다.
// 판정(정상·확인 필요·조치 필요)과 기준은 서버가 정하고 화면은 그대로 보여 준다. 오류 코드는 글자로만 넣는다.
import {type ReactNode, useCallback, useEffect, useState} from 'react';

import {explain, getJson} from '../../api';
import {RefreshIcon} from '../../components/icons';
import {Button, Card, Loading, Notice, PageHeader, formatTime} from '../../components/ui';
import type {QueueStatus, StatusLevel, SystemStatus} from '../../types';

const REFRESH_INTERVAL_MS = 60_000;
const SECONDS_PER_MINUTE = 60;
const SECONDS_PER_HOUR = 3600;
const SECONDS_PER_DAY = 86_400;
const BYTES_PER_GIGABYTE = 1024 ** 3;

const LEVEL_LABELS: Record<StatusLevel, string> = {ok: '정상', warn: '확인 필요', fail: '조치 필요'};

const LEVEL_DOTS: Record<StatusLevel, string> = {ok: 'bg-emerald-500', warn: 'bg-amber-500', fail: 'bg-red-500'};

const OVERALL_NOTICES: Record<StatusLevel, {kind: 'success' | 'warning' | 'error'; text: string}> = {
    ok: {kind: 'success', text: '모든 항목이 정상입니다.'},
    warn: {kind: 'warning', text: '확인이 필요한 항목이 있습니다. 아래 표시를 봅니다.'},
    fail: {kind: 'error', text: '조치가 필요한 항목이 있습니다. 서버에서 docker/doctor LOCAL로 자세히 확인합니다.'},
};

// 문서 작업 상태 이름. 색인 작업은 이 중 queued·running·succeeded·failed·cancelled만 쓴다.
const STATE_LABELS: Record<string, string> = {
    uploading: '업로드 중',
    queued: '대기',
    running: '처리 중',
    succeeded: '완료',
    needs_review: '검토 필요',
    failed: '실패',
    cancelled: '취소',
};

// 초를 "n분"·"n시간 m분"·"n일 m시간"처럼 짧게 보여 준다.
function formatDuration(seconds: number): string {
    if (seconds < SECONDS_PER_MINUTE) {
        return `${seconds}초`;
    }
    if (seconds < SECONDS_PER_HOUR) {
        return `${Math.floor(seconds / SECONDS_PER_MINUTE)}분`;
    }
    if (seconds < SECONDS_PER_DAY) {
        const hours = Math.floor(seconds / SECONDS_PER_HOUR);
        const minutes = Math.floor((seconds % SECONDS_PER_HOUR) / SECONDS_PER_MINUTE);
        return minutes ? `${hours}시간 ${minutes}분` : `${hours}시간`;
    }
    const days = Math.floor(seconds / SECONDS_PER_DAY);
    const hours = Math.floor((seconds % SECONDS_PER_DAY) / SECONDS_PER_HOUR);
    return hours ? `${days}일 ${hours}시간` : `${days}일`;
}

// 바이트를 GB로 보여 준다.
function formatGigabytes(bytes: number): string {
    return `${(bytes / BYTES_PER_GIGABYTE).toFixed(1)} GB`;
}

// 판정 하나를 색 점과 글자로 보여 준다.
function LevelBadge({level}: {level: StatusLevel}) {
    return (
        <span className="inline-flex items-center gap-1.5 text-[12.5px] font-medium text-slate-700">
            <span className={`h-2 w-2 rounded-full ${LEVEL_DOTS[level]}`} />
            {LEVEL_LABELS[level]}
        </span>
    );
}

// 이름과 값 한 줄. alert이면 값을 경고 색으로 보여 준다.
function StatRow({label, children, alert = false}: {label: string; children: ReactNode; alert?: boolean}) {
    return (
        <div className="flex items-baseline justify-between gap-4 py-1.5 text-[13.5px]">
            <dt className="text-slate-500">{label}</dt>
            <dd className={`text-right font-medium tabular-nums ${alert ? 'text-amber-700' : 'text-slate-900'}`}>{children}</dd>
        </div>
    );
}

// 문서 분석 또는 검색 색인 작업 표 하나의 상태 카드.
function QueueCard({title, description, queue, recentHours, waitWarnSeconds}: {
    title: string;
    description: string;
    queue: QueueStatus;
    recentHours: number;
    waitWarnSeconds: number;
}) {
    const longWait = queue.oldest_wait_seconds !== null && queue.oldest_wait_seconds >= waitWarnSeconds;
    const states = Object.entries(queue.counts).sort(([left], [right]) => left.localeCompare(right));

    if (!queue.enabled) {
        return (
            <Card title={title} description={description} actions={<LevelBadge level={queue.level} />}>
                <p className="text-[13.5px] text-slate-600">이 설치는 이 작업을 처리하지 않습니다.</p>
            </Card>
        );
    }

    return (
        <Card title={title} description={description} actions={<LevelBadge level={queue.level} />}>
            <dl className="divide-y divide-slate-100">
                <StatRow label="처리 차례를 기다리는 작업">{queue.waiting.toLocaleString('ko-KR')}개</StatRow>
                <StatRow label="가장 오래 기다린 시간" alert={longWait}>
                    {queue.oldest_wait_seconds === null ? '-' : formatDuration(queue.oldest_wait_seconds)}
                </StatRow>
                <StatRow label="처리 중">{queue.running.toLocaleString('ko-KR')}개</StatRow>
                <StatRow label="처리 중 멈춘 작업" alert={queue.stalled > 0}>{queue.stalled.toLocaleString('ko-KR')}개</StatRow>
                <StatRow label={`최근 ${recentHours}시간 끝난 작업`}>{queue.recent_finished.toLocaleString('ko-KR')}개</StatRow>
                <StatRow label={`최근 ${recentHours}시간 실패`} alert={queue.recent_failed > 0}>
                    {queue.recent_failed.toLocaleString('ko-KR')}개
                    {queue.failure_rate !== null && ` (${(queue.failure_rate * 100).toFixed(1)}%)`}
                </StatRow>
            </dl>
            {queue.recent_errors.length > 0 && (
                <div className="mt-3">
                    <h3 className="text-[12px] font-medium text-slate-500">최근 실패 원인</h3>
                    <ul className="mt-1.5 space-y-1">
                        {queue.recent_errors.map((error) => (
                            <li key={error.code} className="flex justify-between gap-4 text-[12.5px]">
                                <code className="text-slate-700">{error.code}</code>
                                <span className="tabular-nums text-slate-500">{error.count.toLocaleString('ko-KR')}개</span>
                            </li>
                        ))}
                    </ul>
                </div>
            )}
            {states.length > 0 && (
                <p className="mt-3 text-[12px] text-slate-500">
                    전체: {states.map(([state, count]) => `${STATE_LABELS[state] ?? state} ${count.toLocaleString('ko-KR')}`).join(' · ')}
                </p>
            )}
        </Card>
    );
}

// worker 응답 카드.
function WorkersCard({workers}: {workers: SystemStatus['workers']}) {
    return (
        <Card title="문서 처리 worker" description={`최근 ${workers.max_age_seconds}초 안에 응답한 worker입니다.`} actions={<LevelBadge level={workers.level} />}>
            {workers.responding.length === 0 ? (
                <p className="text-[13.5px] text-slate-600">
                    응답 중인 worker가 없습니다. 새로 올린 문서가 처리되지 않습니다.
                    {workers.last_seen_at && ` 마지막 응답: ${formatTime(workers.last_seen_at)}`}
                </p>
            ) : (
                <ul className="divide-y divide-slate-100">
                    {workers.responding.map((worker) => (
                        <li key={worker.worker_id} className="flex justify-between gap-4 py-1.5 text-[13.5px]">
                            <code className="text-slate-700">{worker.worker_id}</code>
                            <span className="text-slate-500">{formatTime(worker.last_seen_at)}</span>
                        </li>
                    ))}
                </ul>
            )}
        </Card>
    );
}

// 검색 엔진 데이터 디스크 카드.
function SearchCard({status}: {status: SystemStatus}) {
    const search = status.search;
    let body: ReactNode;

    if (!search.enabled) {
        body = <p className="text-[13.5px] text-slate-600">이 설치는 검색을 쓰지 않습니다.</p>;
    } else if (!search.available || search.disk_used_percent === null) {
        body = <p className="text-[13.5px] text-slate-600">검색 엔진에 연결하지 못했습니다. 재시작 직후라면 1~3분 뒤 다시 봅니다.</p>;
    } else {
        const used = search.disk_used_percent;
        const barColor = search.level === 'ok' ? 'bg-emerald-500' : search.level === 'warn' ? 'bg-amber-500' : 'bg-red-500';
        body = (
            <div>
                <div className="flex items-baseline justify-between text-[13.5px]">
                    <span className="text-slate-500">데이터 디스크 사용률</span>
                    <span className="font-medium tabular-nums text-slate-900">{used.toFixed(1)}%</span>
                </div>
                <div
                    role="meter"
                    aria-label="검색 데이터 디스크 사용률"
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={used}
                    className="mt-2 h-2 overflow-hidden rounded-full bg-slate-100"
                >
                    <div className={`h-full ${barColor}`} style={{width: `${Math.min(used, 100)}%`}} />
                </div>
                <p className="mt-2 text-[12.5px] text-slate-500">
                    남은 공간 {search.disk_free_bytes === null ? '-' : formatGigabytes(search.disk_free_bytes)}
                    {search.disk_total_bytes !== null && ` / 전체 ${formatGigabytes(search.disk_total_bytes)}`}.
                    {` ${status.search_disk_warn_percent}%부터 확인 필요, ${status.search_disk_fail_percent}%부터 조치 필요(95%에서 검색 엔진이 색인을 멈춤).`}
                </p>
            </div>
        );
    }

    return (
        <Card title="검색 엔진 디스크" actions={<LevelBadge level={search.level} />}>
            {body}
        </Card>
    );
}

export default function SystemStatusPage() {
    const [status, setStatus] = useState<SystemStatus | null>(null);
    const [error, setError] = useState('');
    const [loading, setLoading] = useState(false);

    // 상태를 한 번 읽는다. 실패하면 이전 값을 두고 오류만 보여 준다.
    const load = useCallback(async () => {
        setLoading(true);
        try {
            setStatus(await getJson<SystemStatus>('/api/admin/system-status'));
            setError('');
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setLoading(false);
        }
    }, []);

    // 열 때 읽고 1분마다 다시 읽는다. 화면을 떠나면 멈춘다.
    useEffect(() => {
        load();
        const timer = window.setInterval(load, REFRESH_INTERVAL_MS);
        return () => window.clearInterval(timer);
    }, [load]);

    return (
        <div className="space-y-6">
            <PageHeader
                title="시스템 상태"
                description="문서 처리 worker, 작업 대기·실패, 검색 엔진 디스크를 보여 줍니다. 1분마다 새로 고칩니다."
                actions={
                    <Button icon={<RefreshIcon size={15} />} onClick={load} disabled={loading}>
                        새로 고침
                    </Button>
                }
            />
            <Notice kind="error">{error}</Notice>
            {status === null && !error && <Loading>시스템 상태를 불러오는 중입니다.</Loading>}

            {status !== null && (
                <>
                    <Notice kind={OVERALL_NOTICES[status.level].kind}>
                        {OVERALL_NOTICES[status.level].text} (확인 시각 {formatTime(status.checked_at)})
                    </Notice>
                    <div className="grid gap-4 lg:grid-cols-2">
                        <WorkersCard workers={status.workers} />
                        <SearchCard status={status} />
                        <QueueCard
                            title="문서 분석"
                            description="올린 파일의 분석·OCR 작업입니다. 삭제한 문서는 빼고 셉니다."
                            queue={status.documents}
                            recentHours={status.recent_hours}
                            waitWarnSeconds={status.queue_wait_warn_seconds}
                        />
                        <QueueCard
                            title="검색 색인"
                            description="분석을 마친 문서를 검색 엔진에 넣는 작업입니다."
                            queue={status.search_index}
                            recentHours={status.recent_hours}
                            waitWarnSeconds={status.queue_wait_warn_seconds}
                        />
                    </div>
                </>
            )}
        </div>
    );
}
