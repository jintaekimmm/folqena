// 프로젝트 개요 화면(프로젝트를 열면 처음 보이는 화면).
// - 바로 묻기: 입력한 질문을 채팅 화면으로 넘겨 새 대화로 보낸다.
// - 문서 상태: 완료·처리 중·실패 수와 비율 막대, 최근 올린 파일 5개.
// - 내 최근 대화 5개, 지금 답변 설정(모델·방식·검색어 확장).
// - 프로젝트 관리자만: 최근 7일 실행·실패·응답 시간 요약(사용량 API).
// 각 영역은 따로 읽고, 하나가 실패해도 다른 영역은 보인다.
import {type FormEvent, useEffect, useState} from 'react';
import {Link, useNavigate} from 'react-router';

import {explain, getJson} from '../api';
import {Sparkline} from '../components/charts';
import {ChatIcon, ChevronRightIcon, FileIcon, SendIcon, SettingsIcon, SparkIcon, UploadIcon} from '../components/icons';
import {Card, EmptyState, MODE_LABELS, Notice, StatusBadge, formatTime, linkButtonClass} from '../components/ui';
import type {Conversation, DocumentPage, Page, ProjectSettings, StateCounts, UsageResponse} from '../types';
import {FileBadge} from './FilesPage';
import {projectApi, useProject} from './ProjectLayout';

const RECENT_COUNT = 5;

// 한 API를 읽어 값·오류를 상태로 둔다. 경로가 바뀌면 다시 읽고, 늦게 온 응답은 버린다.
function useLoad<T>(path: string | null): {data: T | null; error: string} {
    const [data, setData] = useState<T | null>(null);
    const [error, setError] = useState('');

    useEffect(() => {
        if (path === null) {
            return;
        }
        let current = true;

        // 경로의 JSON을 읽는다.
        async function load(target: string) {
            try {
                const loaded = await getJson<T>(target);
                if (current) {
                    setData(loaded);
                }
            } catch (failure) {
                if (current) {
                    setError(explain(failure));
                }
            }
        }

        load(path);
        return () => {
            current = false;
        };
    }, [path]);

    return {data, error};
}

// 바로 묻기 칸. 보내면 채팅 화면이 새 대화로 질문을 보낸다.
function AskBox({projectId, projectName}: {projectId: string; projectName: string}) {
    const navigate = useNavigate();
    const [question, setQuestion] = useState('');

    // 질문을 채팅 화면으로 넘긴다.
    function submit(event: FormEvent) {
        event.preventDefault();
        const trimmed = question.trim();
        if (!trimmed) {
            return;
        }
        navigate(`/projects/${projectId}/chat`, {state: {ask: trimmed}});
    }

    return (
        <form onSubmit={submit} className="rounded-lg border border-slate-200 bg-slate-50/60 p-5">
            <div>
                <p className="flex items-center gap-1.5 text-[12.5px] font-medium text-slate-500">
                    <SparkIcon size={14} weight="fill" className="text-brand-600" />
                    문서에 묻기
                </p>
                <p className="mt-1 text-[16px] font-semibold tracking-tight text-slate-900">{projectName}의 문서를 근거로 답합니다</p>
                <div className="mt-3.5 flex items-center gap-2 rounded-md bg-white p-1 ring-1 ring-slate-200 focus-within:ring-slate-400 focus-within:shadow-[0_0_0_3px_rgb(9_9_11/.06)]">
                    <input
                        aria-label="바로 묻기"
                        value={question}
                        maxLength={1000}
                        onChange={(event) => setQuestion(event.target.value)}
                        placeholder="예: 계약 해지 조건이 어떻게 되나요?"
                        className="h-9 min-w-0 flex-1 bg-transparent px-2.5 text-[14px] text-slate-900 placeholder:text-slate-400 focus:outline-none"
                    />
                    <button
                        type="submit"
                        disabled={!question.trim()}
                        className="inline-flex h-8 items-center gap-1.5 rounded-md bg-slate-900 px-3 text-[13px] font-medium text-white transition hover:bg-slate-800 disabled:bg-slate-200 disabled:text-slate-400"
                    >
                        <SendIcon size={15} weight="fill" />
                        묻기
                    </button>
                </div>
            </div>
        </form>
    );
}

// 문서 상태 요약: 숫자 세 칸과 비율 막대(서버가 센 프로젝트 전체 상태별 수).
function DocumentHealth({counts}: {counts: StateCounts}) {
    const total = counts.total;
    const parts = [
        {label: '완료', value: counts.done, color: 'bg-emerald-500'},
        {label: '처리 중', value: counts.processing, color: 'bg-brand-500'},
        {label: '실패·취소', value: counts.problem, color: 'bg-red-500'},
    ];

    return (
        <div className="space-y-3">
            <div className="flex h-2 overflow-hidden rounded-full bg-slate-100" aria-hidden="true">
                {total > 0 &&
                    parts.map((part) => (
                        <div key={part.label} className={`${part.color} border-r-2 border-white last:border-r-0`} style={{width: `${(part.value / total) * 100}%`}} />
                    ))}
            </div>
            <dl className="grid grid-cols-3 gap-2">
                {parts.map((part) => (
                    <div key={part.label}>
                        <dt className="flex items-center gap-1.5 text-[12px] text-slate-500">
                            <span className={`h-2 w-2 rounded-full ${part.color}`} />
                            {part.label}
                        </dt>
                        <dd className="mt-0.5 text-[20px] font-semibold tracking-tight text-slate-950 tabular-nums">{part.value}</dd>
                    </div>
                ))}
            </dl>
        </div>
    );
}

// 관리자용 최근 7일 사용량 요약.
function UsageGlance({projectId}: {projectId: string}) {
    const {data, error} = useLoad<UsageResponse>(`/api/projects/${projectId}/usage?days=7`);

    if (error) {
        return <Notice kind="error">{error}</Notice>;
    }
    if (!data) {
        return <p className="text-[13px] text-slate-400">불러오는 중…</p>;
    }

    const failedRate = data.totals.runs === 0 ? 0 : (data.totals.failed / data.totals.runs) * 100;
    const chat = data.runs.find((row) => row.kind === 'chat') ?? data.runs.find((row) => row.kind === 'answer');
    const byDay = new Map(data.daily.map((row) => [row.day, row.runs]));
    const start = new Date(data.since).getTime();
    const trend = Array.from({length: data.days}, (_, offset) => byDay.get(new Date(start + offset * 86400000).toISOString().slice(0, 10)) ?? 0);

    return (
        <div className="space-y-3">
            <dl className="grid grid-cols-3 gap-2">
                <div>
                    <dt className="text-[12px] text-slate-500">실행</dt>
                    <dd className="mt-0.5 text-[20px] font-semibold tracking-tight tabular-nums">{data.totals.runs.toLocaleString('ko-KR')}</dd>
                </div>
                <div>
                    <dt className="text-[12px] text-slate-500">실패율</dt>
                    <dd className={`mt-0.5 text-[20px] font-semibold tracking-tight tabular-nums ${failedRate >= 5 ? 'text-red-700' : ''}`}>{failedRate.toFixed(1)}%</dd>
                </div>
                <div>
                    <dt className="text-[12px] text-slate-500">답변 시간(95%)</dt>
                    <dd className="mt-0.5 text-[20px] font-semibold tracking-tight tabular-nums">{chat ? `${(chat.p95_ms / 1000).toFixed(1)}초` : '-'}</dd>
                </div>
            </dl>
            <Sparkline values={trend} height={40} />
            <Link to="usage" className="inline-flex items-center gap-1 text-[13px] font-medium text-brand-700 hover:text-brand-800">
                사용량 자세히 보기
                <ChevronRightIcon size={13} weight="bold" />
            </Link>
        </div>
    );
}

// 프로젝트의 지금 상태와 자주 쓰는 동작을 한 화면에 모은다.
export default function OverviewPage() {
    const project = useProject();
    const base = projectApi(project);
    const isAdmin = project.role === 'admin';
    const canUpload = project.role !== 'viewer';

    const documents = useLoad<DocumentPage>(`${base}/documents?deleted=false&limit=${RECENT_COUNT}`);
    const conversations = useLoad<Page<Conversation>>(`${base}/conversations?limit=${RECENT_COUNT}`);
    const settings = useLoad<ProjectSettings>(`${base}/settings`);

    const recentDocuments = documents.data?.items ?? [];
    const recentConversations = conversations.data?.items ?? [];

    return (
        <div className="space-y-5">
            <AskBox projectId={project.id} projectName={project.name} />

            <div className="grid gap-4 lg:grid-cols-3">
                <Card title="문서 상태" description={documents.data ? `파일 ${documents.data.counts.total.toLocaleString('ko-KR')}개` : undefined} className="lg:col-span-1">
                    <Notice kind="error">{documents.error}</Notice>
                    {documents.data && <DocumentHealth counts={documents.data.counts} />}
                </Card>
                <Card
                    title="답변 설정"
                    actions={
                        <Link to="settings" className={linkButtonClass('secondary', 'sm')}>
                            <SettingsIcon size={14} />
                            설정
                        </Link>
                    }
                >
                    <Notice kind="error">{settings.error}</Notice>
                    {settings.data && (
                        <dl className="space-y-2.5 text-[13px]">
                            <div className="flex justify-between gap-3">
                                <dt className="text-slate-500">답변 모델</dt>
                                <dd className="truncate font-medium text-slate-900">{settings.data.effective_model ?? '아직 없음(관련 문단만 보여 줌)'}</dd>
                            </div>
                            <div className="flex justify-between gap-3">
                                <dt className="text-slate-500">답변 방식</dt>
                                <dd className="font-medium text-slate-900">{MODE_LABELS[settings.data.effective_answer_mode]}</dd>
                            </div>
                            <div className="flex justify-between gap-3">
                                <dt className="text-slate-500">검색어 확장</dt>
                                <dd className="font-medium text-slate-900">{settings.data.query_expansion ? '사용' : '사용 안 함'}</dd>
                            </div>
                            <div className="flex justify-between gap-3">
                                <dt className="text-slate-500">원본 페이지 이미지</dt>
                                <dd className="font-medium text-slate-900">{settings.data.page_images ? '사용' : '사용 안 함'}</dd>
                            </div>
                        </dl>
                    )}
                </Card>
                {isAdmin ? (
                    <Card title="최근 7일 사용량">
                        <UsageGlance projectId={project.id} />
                    </Card>
                ) : (
                    <Card title="내 역할">
                        <p className="text-[13px] leading-relaxed text-slate-600">
                            {canUpload ? '파일을 업로드하고 다시 처리할 수 있습니다. 구성원·사용량은 프로젝트 관리자가 봅니다.' : '문서를 보고 질문할 수 있습니다. 파일 업로드는 구성원 이상이 할 수 있습니다.'}
                        </p>
                    </Card>
                )}
            </div>

            <div className="grid gap-4 lg:grid-cols-2">
                <Card
                    padded={false}
                    title="최근 업로드한 파일"
                    actions={
                        <Link to="files" className={linkButtonClass('secondary', 'sm')}>
                            {canUpload ? <UploadIcon size={14} /> : <FileIcon size={14} />}
                            {canUpload ? '업로드·전체 보기' : '전체 보기'}
                        </Link>
                    }
                >
                    <Notice kind="error">{documents.error}</Notice>
                    {documents.data && recentDocuments.length === 0 && (
                        <EmptyState icon={<FileIcon size={22} weight="duotone" />} title="아직 파일이 없습니다">
                            {canUpload ? 'PDF·Word·이미지를 업로드하면 글자와 구조를 읽어 둡니다.' : '구성원이 파일을 업로드하면 여기에 보입니다.'}
                        </EmptyState>
                    )}
                    <ul className="divide-y divide-slate-900/[.05]">
                        {recentDocuments.map((item) => (
                            <li key={item.id}>
                                <Link to={`files/${item.id}`} className="flex items-center gap-3 px-5 py-3 transition-colors hover:bg-slate-50">
                                    <FileBadge filename={item.filename} />
                                    <span className="min-w-0 flex-1">
                                        <span className="block truncate text-[13.5px] font-medium text-slate-900">{item.filename}</span>
                                        <span className="block text-[12px] text-slate-500 tabular-nums">{formatTime(item.created_at)}</span>
                                    </span>
                                    <StatusBadge status={item.status} />
                                </Link>
                            </li>
                        ))}
                    </ul>
                </Card>
                <Card
                    padded={false}
                    title="내 최근 대화"
                    actions={
                        <Link to="chat" className={linkButtonClass('secondary', 'sm')}>
                            <ChatIcon size={14} />
                            채팅 열기
                        </Link>
                    }
                >
                    <Notice kind="error">{conversations.error}</Notice>
                    {conversations.data && recentConversations.length === 0 && (
                        <EmptyState icon={<ChatIcon size={22} weight="duotone" />} title="아직 대화가 없습니다">
                            위 칸에 질문을 적으면 새 대화가 시작됩니다.
                        </EmptyState>
                    )}
                    <ul className="divide-y divide-slate-900/[.05]">
                        {recentConversations.map((item) => (
                            <li key={item.id}>
                                <Link to={`chat/${item.id}`} className="flex items-center gap-3 px-5 py-3 transition-colors hover:bg-slate-50">
                                    <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-slate-100 text-slate-500">
                                        <ChatIcon size={17} weight="duotone" />
                                    </span>
                                    <span className="min-w-0 flex-1">
                                        <span className="block truncate text-[13.5px] font-medium text-slate-900">{item.title}</span>
                                        <span className="block text-[12px] text-slate-500 tabular-nums">{formatTime(item.updated_at)}</span>
                                    </span>
                                    <ChevronRightIcon size={14} className="text-slate-300" />
                                </Link>
                            </li>
                        ))}
                    </ul>
                </Card>
            </div>
        </div>
    );
}
