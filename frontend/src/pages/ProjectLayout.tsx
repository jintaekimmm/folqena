// 프로젝트 화면 틀: 경로 표시, 프로젝트 아이콘·이름·설명·내 역할·문서/구성원 수와 즐겨찾기 버튼.
// 메뉴(파일·채팅·연관 키워드·검색 확인·설정·구성원·사용량)는 사이드바에 있다. 좁은 화면에서는 아래 가로 탭으로도 보인다.
// 하위 화면은 useProject()로 프로젝트 정보를 읽는다.
import {useEffect, useState} from 'react';
import {Link, NavLink, Outlet, useLocation, useOutletContext, useParams} from 'react-router';

import {explain} from '../api';
import {ChevronRightIcon, StarIcon} from '../components/icons';
import {ProjectIcon} from '../components/ProjectIcon';
import {useToast} from '../components/toast';
import {Loading, Notice, ROLE_LABELS, Tag} from '../components/ui';
import {useProjects} from '../projects';
import type {Project} from '../types';

const SECTION_LABELS: Record<string, string> = {
    '': '개요',
    files: '파일',
    chat: '채팅',
    keywords: '연관 키워드',
    search: '검색 확인',
    settings: '설정',
    members: '구성원',
    usage: '사용량',
};

// 좁은 화면용 가로 탭의 현재 위치 표시 스타일을 정한다.
function tabClass({isActive}: {isActive: boolean}): string {
    const base = 'shrink-0 rounded-md px-2.5 py-1 text-[13px] font-medium whitespace-nowrap transition-colors';
    if (isActive) {
        return `${base} bg-slate-900 text-white`;
    }
    return `${base} text-slate-600 hover:bg-slate-100`;
}

// 좁은 화면(사이드바가 숨는 폭)에서만 보이는 프로젝트 메뉴 탭.
function MobileTabs({project}: {project: Project}) {
    const isAdmin = project.role === 'admin';
    const sections = ['', 'files', 'chat', 'keywords', ...(isAdmin ? ['search', 'members', 'usage'] : []), 'settings'];

    return (
        <nav aria-label="프로젝트 메뉴(좁은 화면)" className="-mx-1 flex gap-1 overflow-x-auto px-1 lg:hidden">
            {sections.map((section) => (
                <NavLink key={section || 'overview'} to={section ? section : '.'} end={section === ''} className={tabClass}>
                    {SECTION_LABELS[section]}
                </NavLink>
            ))}
        </nav>
    );
}

// 경로의 프로젝트를 공용 목록에서 찾아 머리 영역과 하위 화면을 그린다.
export default function ProjectLayout() {
    const {projectId = ''} = useParams();
    const location = useLocation();
    const toast = useToast();
    const {projects, error, setPinned} = useProjects();
    const [pinning, setPinning] = useState(false);

    const project = projects?.find((item) => item.id === projectId) ?? null;
    const section = location.pathname.split('/')[3] ?? '';
    const sectionLabel = SECTION_LABELS[section] ?? '';

    useEffect(() => {
        if (project) {
            document.title = sectionLabel ? `${sectionLabel} · ${project.name} · Folqena` : `${project.name} · Folqena`;
        }
        return () => {
            document.title = 'Folqena';
        };
    }, [project, sectionLabel]);

    // 즐겨찾기를 켜거나 끈다.
    async function togglePin(target: Project) {
        setPinning(true);
        try {
            await setPinned(target, !target.pinned);
            toast('success', target.pinned ? '즐겨찾기를 해제했습니다.' : '즐겨찾기에 고정했습니다.');
        } catch (failure) {
            toast('error', explain(failure));
        } finally {
            setPinning(false);
        }
    }

    if (projects === null) {
        return <Loading>프로젝트를 불러오는 중입니다.</Loading>;
    }
    if (!project) {
        return <Notice kind="error">{error || '프로젝트를 찾을 수 없거나 접근 권한이 없습니다. (PROJECT_NOT_FOUND)'}</Notice>;
    }
    // 채팅은 창을 꽉 채우는 자체 틀(얇은 위 막대·대화 목록)을 쓰므로 프로젝트 머리 영역을 그리지 않는다.
    if (section === 'chat') {
        return <Outlet context={project} />;
    }

    return (
        <div className="space-y-6">
            <div className="space-y-4">
                <nav aria-label="경로" className="flex items-center gap-1 text-[13px] text-slate-500">
                    <Link to="/" className="hover:text-slate-900">프로젝트</Link>
                    <ChevronRightIcon size={13} className="text-slate-300" />
                    <Link to="." className="max-w-[16rem] truncate hover:text-slate-900">{project.name}</Link>
                    {sectionLabel && (
                        <>
                            <ChevronRightIcon size={13} className="text-slate-300" />
                            <span className="font-medium text-slate-800">{sectionLabel}</span>
                        </>
                    )}
                </nav>

                <div className="flex flex-wrap items-start gap-4">
                    <ProjectIcon icon={project.icon} color={project.color} size="lg" />
                    <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                            <h1 className="truncate text-[22px] font-semibold tracking-tight text-slate-900">{project.name}</h1>
                            <Tag tone="slate">{ROLE_LABELS[project.role]}</Tag>
                        </div>
                        <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-sm text-slate-500">
                            {project.description && <span className="max-w-2xl truncate">{project.description}</span>}
                            {project.description && <span className="text-slate-300">·</span>}
                            <span className="tabular-nums">문서 {project.document_count}개</span>
                            <span className="text-slate-300">·</span>
                            <span className="tabular-nums">구성원 {project.member_count}명</span>
                        </p>
                    </div>
                    <button
                        type="button"
                        onClick={() => togglePin(project)}
                        disabled={pinning}
                        aria-pressed={project.pinned}
                        className={`inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-[13px] font-medium transition disabled:opacity-60 ${
                            project.pinned ? 'border-amber-200 bg-amber-50 text-amber-700 hover:bg-amber-100' : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                        }`}
                    >
                        <StarIcon filled={project.pinned} size={14} className={project.pinned ? 'text-amber-500' : 'text-slate-400'} />
                        {project.pinned ? '즐겨찾기됨' : '즐겨찾기'}
                    </button>
                </div>

                {project.archived_at && (
                    <Notice>보관한 프로젝트입니다. 문서·분석 결과·대화를 볼 수 있지만 업로드·질문·설정 변경은 할 수 없습니다.</Notice>
                )}
                <MobileTabs project={project} />
            </div>
            <Outlet context={project} />
        </div>
    );
}

// 프로젝트 틀이 넘긴 현재 프로젝트를 읽는다.
export function useProject(): Project {
    return useOutletContext<Project>();
}

// 프로젝트 API 경로 앞부분을 만든다.
export function projectApi(project: Project): string {
    return `/api/projects/${project.id}`;
}
