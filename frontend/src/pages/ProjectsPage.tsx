// 프로젝트 목록 화면. 프로젝트가 수십 개여도 찾기 쉽게 이름·설명 검색, 역할 거르기, 정렬, 표·카드 보기를 둔다.
// 즐겨찾기한 프로젝트는 어떤 정렬에서도 위에 온다. 시스템 관리자는 새 프로젝트를 만든다
// (사이드바 전환기의 "새 프로젝트"는 location.state.createProject로 이 화면의 대화상자를 연다).
import {type FormEvent, type MouseEvent, type ReactNode, useEffect, useMemo, useState} from 'react';
import {Link, useLocation, useNavigate} from 'react-router';

import {explain, sendJson} from '../api';
import {useAuth} from '../auth';
import {FolderIcon, GridIcon, ListIcon, PlusIcon, SearchIcon, StarIcon} from '../components/icons';
import {Modal} from '../components/overlay';
import ProjectDetailsFields, {EMPTY_PROJECT_DETAILS, type ProjectDetails, detailsValid} from '../components/ProjectDetailsFields';
import {ProjectIcon} from '../components/ProjectIcon';
import {useToast} from '../components/toast';
import {Button, Card, EmptyState, Loading, Notice, PageHeader, ROLE_LABELS, Tag, Td, Th, compactSelectClass, formatDate, inputClass, pageOf, Pagination} from '../components/ui';
import {useProjects} from '../projects';
import type {Project, ProjectRole} from '../types';

type SortKey = 'name' | 'created' | 'updated' | 'documents';

const LIST_PAGE_SIZE = 20;
const GRID_PAGE_SIZE = 24;
type ViewKind = 'list' | 'grid';

const SORT_LABELS: Record<SortKey, string> = {
    name: '이름순',
    updated: '최근 변경순',
    created: '최근 만든순',
    documents: '문서 많은순',
};

// 정렬 기준 하나로 두 프로젝트를 비교한다. 같으면 이름순이다.
function compareBy(sort: SortKey, left: Project, right: Project): number {
    let difference = 0;
    if (sort === 'created') {
        difference = right.created_at.localeCompare(left.created_at);
    } else if (sort === 'updated') {
        difference = right.updated_at.localeCompare(left.updated_at);
    } else if (sort === 'documents') {
        difference = right.document_count - left.document_count;
    }
    return difference || left.name.localeCompare(right.name, 'ko');
}

// 검색어·역할·보관 여부로 거르고, 즐겨찾기를 먼저 둔 뒤 고른 기준으로 정렬한 새 배열을 만든다.
// archived가 false면 보관하지 않은 프로젝트만, true면 보관한 프로젝트만 보인다.
function visibleProjects(projects: Project[], query: string, role: ProjectRole | '', sort: SortKey, archived: boolean): Project[] {
    const needle = query.trim().toLocaleLowerCase('ko');

    const filtered = projects.filter((project) => {
        const roleMatches = role === '' || project.role === role;
        const archiveMatches = (project.archived_at !== null) === archived;
        const text = `${project.name}\n${project.description}`.toLocaleLowerCase('ko');
        return roleMatches && archiveMatches && (!needle || text.includes(needle));
    });

    return filtered.sort((left, right) => {
        if (left.pinned !== right.pinned) {
            return left.pinned ? -1 : 1;
        }
        return compareBy(sort, left, right);
    });
}

// 즐겨찾기 별 버튼. 줄·카드 링크 안에 있어도 이동하지 않고 즐겨찾기만 바꾼다.
function PinButton({project, onToggle}: {project: Project; onToggle: (project: Project) => void}) {
    // 링크 이동을 막고 즐겨찾기를 바꾼다.
    function handleClick(event: MouseEvent<HTMLButtonElement>) {
        event.preventDefault();
        event.stopPropagation();
        onToggle(project);
    }

    return (
        <button
            type="button"
            onClick={handleClick}
            aria-pressed={project.pinned}
            aria-label={project.pinned ? `${project.name} 즐겨찾기 해제` : `${project.name} 즐겨찾기`}
            title={project.pinned ? '즐겨찾기 해제' : '즐겨찾기'}
            className={`rounded-md p-1 transition ${project.pinned ? 'text-amber-400 hover:text-amber-500' : 'text-slate-300 hover:bg-slate-100 hover:text-slate-500'}`}
        >
            <StarIcon filled={project.pinned} size={16} />
        </button>
    );
}

// 표 보기: 한 줄에 아이콘·이름·설명·역할·문서·구성원·변경일.
function ProjectTable({projects, onToggle, footer}: {projects: Project[]; onToggle: (project: Project) => void; footer: ReactNode}) {
    const navigate = useNavigate();

    return (
        <Card padded={false}>
            <div className="overflow-x-auto">
                <table className="w-full min-w-[36rem]">
                    <thead>
                        <tr>
                            <Th className="w-10 pr-0"><span className="sr-only">즐겨찾기</span></Th>
                            <Th>프로젝트</Th>
                            <Th className="w-24">내 역할</Th>
                            <Th className="w-20 text-right">문서</Th>
                            <Th className="hidden w-20 text-right md:table-cell">구성원</Th>
                            <Th className="hidden w-32 md:table-cell">최근 변경</Th>
                        </tr>
                    </thead>
                    <tbody>
                        {projects.map((project) => (
                            <tr key={project.id} onClick={() => navigate(`/projects/${project.id}`)} className="cursor-pointer transition-colors hover:bg-slate-50">
                                <Td className="pr-0">
                                    <PinButton project={project} onToggle={onToggle} />
                                </Td>
                                <Td>
                                    <div className="flex min-w-0 items-center gap-3">
                                        <ProjectIcon icon={project.icon} color={project.color} size="md" />
                                        <div className="min-w-0">
                                            <Link
                                                to={`/projects/${project.id}`}
                                                onClick={(event) => event.stopPropagation()}
                                                className="block truncate font-medium text-slate-900 hover:underline"
                                            >
                                                {project.name}
                                            </Link>
                                            {project.archived_at && <Tag tone="slate">보관됨</Tag>}
                                            <p className="truncate text-xs text-slate-500">{project.description || '설명 없음'}</p>
                                        </div>
                                    </div>
                                </Td>
                                <Td><Tag>{ROLE_LABELS[project.role]}</Tag></Td>
                                <Td className="text-right text-slate-600 tabular-nums">{project.document_count}</Td>
                                <Td className="hidden text-right text-slate-600 tabular-nums md:table-cell">{project.member_count}</Td>
                                <Td className="hidden whitespace-nowrap text-slate-500 tabular-nums md:table-cell">{formatDate(project.updated_at)}</Td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
            {footer}
        </Card>
    );
}

// 카드 보기: 아이콘·이름·설명 두 줄·숫자.
function ProjectGrid({projects, onToggle}: {projects: Project[]; onToggle: (project: Project) => void}) {
    return (
        <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
            {projects.map((project) => (
                <li key={project.id}>
                    <Link
                        to={`/projects/${project.id}`}
                        className="group flex h-full flex-col rounded-lg border border-slate-200 bg-white p-4 transition hover:border-slate-300 hover:shadow-[0_2px_8px_-2px_rgb(9_9_11/.08)]"
                    >
                        <div className="flex items-start gap-3">
                            <ProjectIcon icon={project.icon} color={project.color} size="md" />
                            <div className="min-w-0 flex-1">
                                <p className="truncate font-medium text-slate-900">{project.name}</p>
                                {project.archived_at && <Tag tone="slate">보관됨</Tag>}
                                <p className="text-xs text-slate-500">{ROLE_LABELS[project.role]}</p>
                            </div>
                            <PinButton project={project} onToggle={onToggle} />
                        </div>
                        <p className="mt-3 line-clamp-2 min-h-10 text-sm text-slate-500">{project.description || '설명 없음'}</p>
                        <p className="mt-4 flex gap-3 border-t border-slate-100 pt-3 text-xs text-slate-500 tabular-nums">
                            <span>문서 {project.document_count}</span>
                            <span>구성원 {project.member_count}</span>
                            <span className="ml-auto">{formatDate(project.updated_at)}</span>
                        </p>
                    </Link>
                </li>
            ))}
        </ul>
    );
}

// 보기 방식 전환 버튼 한 쌍.
function ViewToggle({view, onChange}: {view: ViewKind; onChange: (view: ViewKind) => void}) {
    const base = 'flex h-8 w-8 items-center justify-center rounded-md transition';
    return (
        <div className="flex rounded-lg border border-slate-200 bg-white p-0.5" role="group" aria-label="보기 방식">
            <button type="button" aria-label="표로 보기" aria-pressed={view === 'list'} onClick={() => onChange('list')} className={`${base} ${view === 'list' ? 'bg-slate-100 text-slate-900' : 'text-slate-400 hover:text-slate-700'}`}>
                <ListIcon size={16} />
            </button>
            <button type="button" aria-label="카드로 보기" aria-pressed={view === 'grid'} onClick={() => onChange('grid')} className={`${base} ${view === 'grid' ? 'bg-slate-100 text-slate-900' : 'text-slate-400 hover:text-slate-700'}`}>
                <GridIcon size={16} />
            </button>
        </div>
    );
}

// 새 프로젝트 대화상자. 만들면 그 프로젝트의 파일 화면으로 옮겨 간다.
function CreateProjectModal({open, onClose}: {open: boolean; onClose: () => void}) {
    const navigate = useNavigate();
    const toast = useToast();
    const {reload} = useProjects();
    const [details, setDetails] = useState<ProjectDetails>(EMPTY_PROJECT_DETAILS);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);

    useEffect(() => {
        if (open) {
            setDetails(EMPTY_PROJECT_DETAILS);
            setError('');
        }
    }, [open]);

    // 입력값으로 프로젝트를 만든다.
    async function submit(event: FormEvent) {
        event.preventDefault();
        setBusy(true);
        setError('');
        try {
            const created = await sendJson<Project>('POST', '/api/projects', {
                name: details.name.trim(),
                description: details.description.trim(),
                icon: details.icon,
                color: details.color,
            });
            await reload();
            toast('success', `${created.name} 프로젝트를 만들었습니다.`);
            onClose();
            navigate(`/projects/${created.id}`);
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setBusy(false);
        }
    }

    return (
        <Modal
            open={open}
            size="lg"
            title="새 프로젝트"
            description="만든 사람이 프로젝트 관리자가 됩니다. 아이콘·색은 나중에 설정에서 바꿀 수 있습니다."
            onClose={onClose}
            footer={
                <>
                    <Button onClick={onClose} disabled={busy}>취소</Button>
                    <Button kind="primary" type="submit" form="create-project-form" disabled={busy || !detailsValid(details)}>
                        {busy ? '만드는 중…' : '만들기'}
                    </Button>
                </>
            }
        >
            <form id="create-project-form" onSubmit={submit} className="space-y-4">
                <ProjectDetailsFields value={details} onChange={setDetails} disabled={busy} autoFocus />
                <Notice kind="error">{error}</Notice>
            </form>
        </Modal>
    );
}

// 내가 볼 수 있는 프로젝트를 찾고 열 수 있게 보여 준다.
export default function ProjectsPage() {
    const {user} = useAuth();
    const toast = useToast();
    const location = useLocation();
    const navigate = useNavigate();
    const {projects, error, setPinned} = useProjects();
    const [query, setQuery] = useState('');
    const [role, setRole] = useState<ProjectRole | ''>('');
    const [sort, setSort] = useState<SortKey>('name');
    const [view, setView] = useState<ViewKind>('list');
    const [creating, setCreating] = useState(false);
    const [showArchived, setShowArchived] = useState(false);

    const [offset, setOffset] = useState(0);
    const shown = useMemo(() => visibleProjects(projects ?? [], query, role, sort, showArchived), [projects, query, role, sort, showArchived]);
    const pageSize = view === 'list' ? LIST_PAGE_SIZE : GRID_PAGE_SIZE;
    const visible = pageOf(shown, offset, pageSize);

    // 검색어·거르기·정렬·보기 방식이 바뀌면 첫 쪽부터 본다.
    useEffect(() => {
        setOffset(0);
    }, [query, role, sort, view, showArchived]);

    const pagination = <Pagination total={shown.length} offset={offset} limit={pageSize} onChange={setOffset} />;
    const filtering = query.trim() !== '' || role !== '';

    useEffect(() => {
        document.title = '프로젝트 · Folqena';
    }, []);

    // 사이드바 전환기의 "새 프로젝트"로 왔으면 대화상자를 열고, 뒤로 가기에 다시 열리지 않게 state를 지운다.
    useEffect(() => {
        const state = location.state as {createProject?: boolean} | null;
        if (state?.createProject && user?.is_system_admin) {
            setCreating(true);
            navigate('.', {replace: true, state: null});
        }
    }, [location.state, navigate, user?.is_system_admin]);

    // 즐겨찾기를 바꾸고 결과를 알린다.
    async function togglePin(project: Project) {
        try {
            await setPinned(project, !project.pinned);
        } catch (failure) {
            toast('error', explain(failure));
        }
    }

    const total = projects?.length ?? 0;
    const description = user?.is_system_admin
        ? '모든 프로젝트를 볼 수 있습니다. 프로젝트마다 문서·채팅·권한이 따로 관리됩니다.'
        : `${user?.display_name}님이 참여한 프로젝트입니다. 프로젝트마다 문서·채팅·권한이 따로 관리됩니다.`;

    return (
        <div className="space-y-5">
            <PageHeader
                title="프로젝트"
                description={description}
                actions={
                    user?.is_system_admin && (
                        <Button kind="primary" icon={<PlusIcon size={16} />} onClick={() => setCreating(true)}>
                            새 프로젝트
                        </Button>
                    )
                }
            />
            <Notice kind="error">{error}</Notice>
            {projects === null && <Loading>프로젝트를 불러오는 중입니다.</Loading>}

            {projects !== null && total === 0 && (
                <Card>
                    <EmptyState icon={<FolderIcon size={22} />} title="아직 프로젝트가 없습니다">
                        {user?.is_system_admin ? '오른쪽 위 "새 프로젝트"로 첫 프로젝트를 만드세요.' : '관리자에게 프로젝트 구성원 추가를 요청하세요.'}
                    </EmptyState>
                </Card>
            )}

            {total > 0 && (
                <>
                    <form role="search" onSubmit={(event) => event.preventDefault()} className="flex flex-wrap items-center gap-2">
                        <label className="relative min-w-[14rem] flex-1 sm:max-w-sm">
                            <span className="sr-only">프로젝트 찾기</span>
                            <SearchIcon size={15} className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-slate-400" />
                            <input
                                type="search"
                                value={query}
                                maxLength={100}
                                onChange={(event) => setQuery(event.target.value)}
                                placeholder="이름·설명으로 찾기"
                                className={`${inputClass} pl-9`}
                            />
                        </label>
                        <select aria-label="역할 필터" value={role} onChange={(event) => setRole(event.target.value as ProjectRole | '')} className={compactSelectClass}>
                            <option value="">모든 역할</option>
                            <option value="admin">관리자</option>
                            <option value="member">구성원</option>
                            <option value="viewer">조회자</option>
                        </select>
                        <select aria-label="보관 여부 필터" value={showArchived ? 'archived' : 'active'} onChange={(event) => setShowArchived(event.target.value === 'archived')} className={compactSelectClass}>
                            <option value="active">사용 중</option>
                            <option value="archived">보관됨</option>
                        </select>
                        <select aria-label="정렬" value={sort} onChange={(event) => setSort(event.target.value as SortKey)} className={compactSelectClass}>
                            {(Object.keys(SORT_LABELS) as SortKey[]).map((key) => (
                                <option key={key} value={key}>{SORT_LABELS[key]}</option>
                            ))}
                        </select>
                        <span className="ml-auto text-sm text-slate-500 tabular-nums">
                            {filtering ? `${total}개 중 ${shown.length}개` : `${total}개`}
                        </span>
                        <ViewToggle view={view} onChange={setView} />
                    </form>

                    {shown.length === 0 && (
                        <Card>
                            <EmptyState icon={<SearchIcon size={22} />} title="조건에 맞는 프로젝트가 없습니다">
                                검색어나 필터를 바꿔 보세요.
                            </EmptyState>
                        </Card>
                    )}
                    {shown.length > 0 && view === 'list' && <ProjectTable projects={visible} onToggle={togglePin} footer={pagination} />}
                    {shown.length > 0 && view === 'grid' && (
                        <>
                            <ProjectGrid projects={visible} onToggle={togglePin} />
                            {shown.length > pageSize && <div className="rounded-lg bg-white shadow-card">{pagination}</div>}
                        </>
                    )}
                </>
            )}

            <CreateProjectModal open={creating} onClose={() => setCreating(false)} />
        </div>
    );
}
