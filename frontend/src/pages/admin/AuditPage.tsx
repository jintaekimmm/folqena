// 감사 기록 화면(시스템 관리자): 로그인·계정·프로젝트·구성원·설정 변경 기록을 50건씩 쪽을 나눠 본다.
// 분류(로그인·로그인 실패·계정·프로젝트·구성원·모델·시스템 설정)와 검색어(한 사람·대상 로그인 ID·프로젝트 이름)로
// 서버가 거르고, 받은 쪽을 날짜별로 묶어 보여 준다. 실패한 로그인은 경고 색으로 표시한다.
// detail은 키·값 꼬리표로 글자로만 넣는다.
import {type ReactNode, useEffect, useState} from 'react';

import {explain, getJson} from '../../api';
import {ChipIcon, FolderIcon, type IconProps, SearchIcon, SettingsIcon, ShieldIcon, UserIcon, UsersIcon, WarningIcon} from '../../components/icons';
import {Card, EmptyState, Loading, Notice, PageHeader, Pagination, compactSelectClass, useDebounced} from '../../components/ui';
import type {AuditEvent, Page} from '../../types';

type Category = 'login' | 'login_failed' | 'account' | 'project' | 'member' | 'model' | 'system';

const PAGE_SIZE = 50;

const ACTION_NAMES: Record<string, string> = {
    'login.succeeded': '로그인',
    'login.failed': '로그인 실패',
    'user.created': '계정 생성',
    'user.updated': '계정 변경',
    'password.changed': '비밀번호 변경',
    'password.reset': '비밀번호 재설정',
    'project.created': '프로젝트 생성',
    'project.renamed': '프로젝트 이름 변경',
    'project.updated': '프로젝트 정보 변경',
    'project.settings_changed': '프로젝트 설정 변경',
    'project.synonyms_changed': '동의어 사전 변경',
    'project.agent_created': '에이전트 추가',
    'project.agent_updated': '에이전트 수정',
    'project.agent_deleted': '에이전트 삭제',
    'member.added': '구성원 추가',
    'member.role_changed': '역할 변경',
    'member.removed': '구성원 제거',
    'model.added': '모델 등록',
    'model.removed': '모델 삭제',
    'system_model.changed': '시스템 기본 모델 변경',
    'system_model.reset': '시스템 기본 모델 되돌림',
    'system_answer_mode.changed': '시스템 답변 방식 변경',
    'system_settings.changed': '시스템 설정 변경',
    'system_settings.documents_changed': '문서 분석 설정 변경',
    'system_settings.usage_changed': '사용량 기록 설정 변경',
    'system_settings.security_changed': '로그인·보안 설정 변경',
};

const CATEGORIES: {key: Category; label: string; icon: (props: IconProps) => ReactNode}[] = [
    {key: 'login', label: '로그인', icon: UserIcon},
    {key: 'login_failed', label: '로그인 실패', icon: WarningIcon},
    {key: 'account', label: '계정', icon: ShieldIcon},
    {key: 'project', label: '프로젝트', icon: FolderIcon},
    {key: 'member', label: '구성원', icon: UsersIcon},
    {key: 'model', label: '모델', icon: ChipIcon},
    {key: 'system', label: '시스템 설정', icon: SettingsIcon},
];

// 동작 이름의 분류를 정한다.
function categoryOf(action: string): Category {
    if (action.startsWith('login.')) {
        return 'login';
    }
    if (action.startsWith('user.') || action.startsWith('password.')) {
        return 'account';
    }
    if (action.startsWith('project.')) {
        return 'project';
    }
    if (action.startsWith('member.')) {
        return 'member';
    }
    if (action.startsWith('system_settings.')) {
        return 'system';
    }
    return 'model';
}

// detail 값을 짧은 글자로 바꾼다(문자열은 그대로, 나머지는 JSON).
function detailText(value: unknown): string {
    if (typeof value === 'string') {
        return value;
    }
    return JSON.stringify(value);
}

// 기록을 화면 날짜(현지 시간)별로 묶는다. 순서는 받은 순서(최신 먼저)를 유지한다.
function groupByDay(events: AuditEvent[]): {day: string; events: AuditEvent[]}[] {
    const groups: {day: string; events: AuditEvent[]}[] = [];
    for (const event of events) {
        const day = new Date(event.created_at).toLocaleDateString('ko-KR', {year: 'numeric', month: 'long', day: 'numeric', weekday: 'short'});
        const last = groups[groups.length - 1];
        if (last && last.day === day) {
            last.events.push(event);
        } else {
            groups.push({day, events: [event]});
        }
    }
    return groups;
}

// 기록 한 줄: 시각·분류 아이콘·동작·사람→대상·프로젝트·detail 꼬리표.
function EventRow({event}: {event: AuditEvent}) {
    const category = CATEGORIES.find((item) => item.key === categoryOf(event.action)) ?? CATEGORIES[0];
    const failed = event.action === 'login.failed';
    const Icon = failed ? WarningIcon : category.icon;
    const details = Object.entries(event.detail);

    return (
        <li className="flex gap-3 px-5 py-3">
            <span className={`mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg ${failed ? 'bg-red-50 text-red-600' : 'bg-slate-100 text-slate-500'}`}>
                <Icon size={15} weight="duotone" />
            </span>
            <div className="min-w-0 flex-1">
                <p className="flex flex-wrap items-baseline gap-x-2 text-[13.5px]">
                    <span className={`font-medium ${failed ? 'text-red-700' : 'text-slate-900'}`}>{ACTION_NAMES[event.action] ?? event.action}</span>
                    <span className="text-slate-500">
                        <span className="font-mono text-[12.5px]">{event.actor_login ?? '시스템'}</span>
                        {event.target_login && event.target_login !== event.actor_login && (
                            <>
                                {' → '}
                                <span className="font-mono text-[12.5px]">{event.target_login}</span>
                            </>
                        )}
                    </span>
                    {event.project_name && <span className="text-slate-500">· {event.project_name}</span>}
                </p>
                {details.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap gap-1">
                        {details.map(([key, value]) => (
                            <span key={key} className="inline-flex max-w-full items-center gap-1 rounded-md bg-slate-50 px-1.5 py-0.5 text-[11.5px] ring-1 ring-slate-900/[.06] ring-inset">
                                <span className="text-slate-400">{key}</span>
                                <span className="truncate font-mono text-slate-700">{detailText(value)}</span>
                            </span>
                        ))}
                    </div>
                )}
            </div>
            <time className="shrink-0 text-[12px] text-slate-400 tabular-nums" dateTime={event.created_at}>
                {new Date(event.created_at).toLocaleTimeString('ko-KR', {hour: '2-digit', minute: '2-digit'})}
            </time>
        </li>
    );
}

// 감사 기록을 서버에서 한 쪽씩 거르고 날짜별로 보여 준다.
export default function AuditPage() {
    const [page, setPage] = useState<Page<AuditEvent> | null>(null);
    const [error, setError] = useState('');
    const [query, setQuery] = useState('');
    const [category, setCategory] = useState<Category | ''>('');
    const [offset, setOffset] = useState(0);
    const searchText = useDebounced(query.trim());

    useEffect(() => {
        document.title = '감사 기록 · Folqena';
    }, []);

    // 검색어·분류가 바뀌면 첫 쪽부터 본다.
    useEffect(() => {
        setOffset(0);
    }, [searchText, category]);

    useEffect(() => {
        let current = true;

        // 지금 조건의 한 쪽을 읽는다. 늦게 온 응답은 버린다.
        async function load() {
            const params = new URLSearchParams({offset: String(offset), limit: String(PAGE_SIZE)});
            if (searchText) {
                params.set('q', searchText);
            }
            if (category) {
                params.set('category', category);
            }
            try {
                const loaded = await getJson<Page<AuditEvent>>(`/api/admin/audit?${params}`);
                if (current) {
                    setPage(loaded);
                    setError('');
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
    }, [offset, searchText, category]);

    const filtering = searchText !== '' || category !== '';

    return (
        <div className="space-y-6">
            <PageHeader title="감사 기록" description="로그인·계정·프로젝트·구성원·모델 변경 기록입니다. 비밀번호·토큰은 기록하지 않습니다." />
            <Notice kind="error">{error}</Notice>
            {page === null && !error && <Loading>감사 기록을 불러오는 중입니다.</Loading>}

            {page !== null && (
                <Card
                    padded={false}
                    title={filtering ? `조건에 맞는 기록 ${page.total.toLocaleString('ko-KR')}건` : `기록 ${page.total.toLocaleString('ko-KR')}건`}
                    actions={
                        <>
                            <label className="relative">
                                <span className="sr-only">기록 찾기</span>
                                <SearchIcon size={15} className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-slate-400" />
                                <input type="search" value={query} maxLength={100} onChange={(event) => setQuery(event.target.value)} placeholder="로그인 ID·프로젝트" className={`${compactSelectClass} w-52 pl-8`} />
                            </label>
                            <select aria-label="분류 필터" value={category} onChange={(event) => setCategory(event.target.value as Category | '')} className={compactSelectClass}>
                                <option value="">모든 분류</option>
                                {CATEGORIES.map((item) => (
                                    <option key={item.key} value={item.key}>{item.label}</option>
                                ))}
                            </select>
                        </>
                    }
                >
                    {page.items.length === 0 && <EmptyState icon={<ShieldIcon size={22} weight="duotone" />} title="조건에 맞는 기록이 없습니다" />}
                    {groupByDay(page.items).map((group) => (
                        <section key={group.day}>
                            <h3 className="sticky top-0 border-y border-slate-900/[.05] bg-slate-50/90 px-5 py-1.5 text-[12px] font-medium text-slate-500 backdrop-blur first:border-t-0">{group.day}</h3>
                            <ul className="divide-y divide-slate-900/[.04]">
                                {group.events.map((event, index) => (
                                    <EventRow key={`${event.created_at}-${index}`} event={event} />
                                ))}
                            </ul>
                        </section>
                    ))}
                    <Pagination total={page.total} offset={page.offset} limit={page.limit} onChange={setOffset} unit="건" />
                </Card>
            )}
        </div>
    );
}
