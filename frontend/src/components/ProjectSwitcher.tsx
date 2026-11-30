// 사이드바 위쪽의 프로젝트 전환기. 프로젝트가 수십 개여도 사이드바에 모두 늘어놓지 않고,
// 눌러서(또는 ⌘K·Ctrl+K) 여는 목록에서 이름·설명으로 찾아 옮겨 간다.
// 목록은 즐겨찾기 먼저·이름순이고, ↑↓로 고르고 Enter로 열며 Esc·바깥 누르기로 닫는다.
// 다른 프로젝트로 옮길 때 지금 보던 메뉴(파일·채팅 등)를 유지하되, 그 프로젝트에서 볼 권한이 없는 메뉴면 개요를 연다.
import {type KeyboardEvent, useEffect, useId, useMemo, useRef, useState} from 'react';
import {Link, useLocation, useNavigate} from 'react-router';

import {useAuth} from '../auth';
import {pinnedFirst, useProjects} from '../projects';
import type {Project} from '../types';
import {CheckIcon, ChevronUpDownIcon, FolderIcon, PlusIcon, SearchIcon, StarIcon} from './icons';
import {ProjectIcon} from './ProjectIcon';
import {ROLE_LABELS} from './ui';

const SECTIONS = ['', 'files', 'chat', 'keywords', 'settings', 'members', 'usage'] as const;
const ADMIN_SECTIONS = new Set<string>(['members', 'usage']);

// 지금 경로에서 프로젝트 안 메뉴 이름을 읽는다. 개요·프로젝트 밖·모르는 메뉴면 빈 문자열(개요)이다.
function currentSection(pathname: string): string {
    const parts = pathname.split('/');
    const section = parts[1] === 'projects' ? (parts[3] ?? '') : '';
    return (SECTIONS as readonly string[]).includes(section) ? section : '';
}

// 검색어가 이름이나 설명에 들어 있는 프로젝트만 남긴다(대소문자 무시).
function filterProjects(projects: Project[], query: string): Project[] {
    const needle = query.trim().toLocaleLowerCase('ko');
    if (!needle) {
        return projects;
    }
    return projects.filter((project) => {
        const name = project.name.toLocaleLowerCase('ko');
        const description = project.description.toLocaleLowerCase('ko');
        return name.includes(needle) || description.includes(needle);
    });
}

// 목록의 index번째 줄 위에 붙일 묶음 제목을 정한다. 묶음이 시작되는 줄이 아니면 빈 문자열이다.
// 검색 중에는 첫 줄에 결과 수만, 아니면 즐겨찾기·프로젝트 묶음의 첫 줄에 제목을 붙인다.
function groupHeading(matches: Project[], index: number, searching: boolean): string {
    if (searching) {
        return index === 0 ? `검색 결과 ${matches.length}개` : '';
    }

    const project = matches[index];
    const previous = index > 0 ? matches[index - 1] : null;
    if (project.pinned && previous === null) {
        return '즐겨찾기';
    }
    if (!project.pinned && (previous === null || previous.pinned)) {
        return '프로젝트';
    }
    return '';
}

// 운영체제에 맞는 단축키 표기를 만든다.
function shortcutLabel(): string {
    const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform);
    return isMac ? '⌘K' : 'Ctrl K';
}

// 프로젝트 전환 버튼과 펼침 목록. shortcut이 참인 한 곳에서만 ⌘K·Ctrl+K를 받는다.
export default function ProjectSwitcher({currentId, shortcut = false}: {currentId: string | null; shortcut?: boolean}) {
    const {user} = useAuth();
    const {projects} = useProjects();
    const navigate = useNavigate();
    const location = useLocation();
    const [open, setOpen] = useState(false);
    const [query, setQuery] = useState('');
    const [active, setActive] = useState(0);
    const rootRef = useRef<HTMLDivElement>(null);
    const buttonRef = useRef<HTMLButtonElement>(null);
    const listId = useId();

    const current = projects?.find((project) => project.id === currentId) ?? null;
    const matches = useMemo(() => filterProjects(pinnedFirst(projects ?? []), query), [projects, query]);
    const searching = query.trim().length > 0;

    // 목록을 열고 검색어·선택 위치를 처음으로 되돌린다.
    function openList() {
        setQuery('');
        setActive(0);
        setOpen(true);
    }

    // 목록을 닫고 버튼으로 초점을 돌려준다.
    function closeList() {
        setOpen(false);
        buttonRef.current?.focus();
    }

    // 고른 프로젝트로 옮겨 간다. 지금 메뉴를 유지하되 권한 밖이면 개요로 간다.
    function choose(project: Project) {
        const section = currentSection(location.pathname);
        const allowed = !ADMIN_SECTIONS.has(section) || project.role === 'admin';
        const target = allowed ? section : '';
        setOpen(false);
        navigate(target ? `/projects/${project.id}/${target}` : `/projects/${project.id}`);
    }

    // 검색칸의 ↑↓·Enter·Esc를 처리한다.
    function handleKey(event: KeyboardEvent<HTMLInputElement>) {
        if (event.key === 'ArrowDown') {
            event.preventDefault();
            setActive((index) => Math.min(index + 1, matches.length - 1));
        } else if (event.key === 'ArrowUp') {
            event.preventDefault();
            setActive((index) => Math.max(index - 1, 0));
        } else if (event.key === 'Enter') {
            event.preventDefault();
            const target = matches[active];
            if (target) {
                choose(target);
            }
        } else if (event.key === 'Escape') {
            event.preventDefault();
            closeList();
        }
    }

    // 바깥을 누르면 닫는다.
    useEffect(() => {
        if (!open) {
            return;
        }

        // 누른 곳이 전환기 밖이면 닫는다.
        function handlePointer(event: MouseEvent) {
            if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
                setOpen(false);
            }
        }

        document.addEventListener('mousedown', handlePointer);
        return () => document.removeEventListener('mousedown', handlePointer);
    }, [open]);

    // ⌘K·Ctrl+K로 열고 닫는다.
    useEffect(() => {
        if (!shortcut) {
            return;
        }

        // 단축키를 눌렀으면 목록을 토글한다.
        function handleShortcut(event: globalThis.KeyboardEvent) {
            const pressed = (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k';
            if (!pressed) {
                return;
            }
            event.preventDefault();
            setOpen((wasOpen) => {
                if (!wasOpen) {
                    setQuery('');
                    setActive(0);
                }
                return !wasOpen;
            });
        }

        window.addEventListener('keydown', handleShortcut);
        return () => window.removeEventListener('keydown', handleShortcut);
    }, [shortcut]);

    // 키보드로 고른 줄이 보이도록 목록을 굴린다.
    useEffect(() => {
        if (open) {
            document.getElementById(`${listId}-${active}`)?.scrollIntoView({block: 'nearest'});
        }
    }, [open, active, listId]);

    return (
        <div ref={rootRef} className="relative">
            <button
                ref={buttonRef}
                type="button"
                aria-haspopup="listbox"
                aria-expanded={open}
                aria-label={current ? `프로젝트 전환: 지금 ${current.name}` : '프로젝트 선택'}
                onClick={() => (open ? setOpen(false) : openList())}
                className={`flex w-full items-center gap-2.5 rounded-lg border px-2.5 py-2 text-left transition ${
                    open ? 'border-slate-300 bg-white shadow-pop' : 'border-slate-200 bg-white hover:border-slate-300'
                }`}
            >
                {current ? (
                    <ProjectIcon icon={current.icon} color={current.color} size="sm" />
                ) : (
                    <span className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-dashed border-slate-300 text-slate-400">
                        <FolderIcon size={15} />
                    </span>
                )}
                <span className="min-w-0 flex-1 leading-tight">
                    <span className="block truncate text-[14px] font-semibold text-slate-900">{current?.name ?? '프로젝트 선택'}</span>
                    <span className="block truncate text-[12px] text-slate-500">
                        {current ? ROLE_LABELS[current.role] : `${projects?.length ?? 0}개 프로젝트`}
                    </span>
                </span>
                <ChevronUpDownIcon size={15} className="shrink-0 text-slate-400" />
            </button>

            {open && (
                <div className="animate-pop-in absolute top-full left-0 z-50 mt-1.5 w-[min(20rem,calc(100vw-2rem))] overflow-hidden rounded-lg bg-white shadow-pop">
                    <div className="flex items-center gap-2 border-b border-slate-100 px-3">
                        <SearchIcon size={15} className="shrink-0 text-slate-400" />
                        <input
                            autoFocus
                            role="combobox"
                            aria-label="프로젝트 찾기"
                            aria-controls={listId}
                            aria-expanded="true"
                            aria-activedescendant={matches.length > 0 ? `${listId}-${active}` : undefined}
                            placeholder="프로젝트 이름·설명으로 찾기"
                            value={query}
                            maxLength={100}
                            onChange={(event) => {
                                setQuery(event.target.value);
                                setActive(0);
                            }}
                            onKeyDown={handleKey}
                            className="h-10 min-w-0 flex-1 bg-transparent text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none"
                        />
                        <kbd className="hidden rounded border border-slate-200 px-1.5 py-0.5 font-sans text-[10px] text-slate-400 sm:block">Esc</kbd>
                    </div>

                    <ul id={listId} role="listbox" aria-label="프로젝트" className="max-h-80 overflow-y-auto p-1.5">
                        {matches.length === 0 && (
                            <li className="px-3 py-6 text-center text-sm text-slate-500">
                                {searching ? '찾는 프로젝트가 없습니다.' : '볼 수 있는 프로젝트가 없습니다.'}
                            </li>
                        )}
                        {matches.map((project, index) => {
                            const heading = groupHeading(matches, index, searching);
                            const selected = project.id === currentId;
                            return (
                                <li key={project.id} role="presentation">
                                    {heading && <p className="px-2 pt-2 pb-1 text-[11px] font-semibold text-slate-400">{heading}</p>}
                                    <div
                                        id={`${listId}-${index}`}
                                        role="option"
                                        aria-selected={index === active}
                                        onMouseEnter={() => setActive(index)}
                                        onClick={() => choose(project)}
                                        className={`flex cursor-pointer items-center gap-2.5 rounded-lg px-2 py-1.5 ${index === active ? 'bg-slate-100' : ''}`}
                                    >
                                        <ProjectIcon icon={project.icon} color={project.color} size="sm" />
                                        <span className="min-w-0 flex-1 leading-tight">
                                            <span className="flex items-center gap-1.5">
                                                <span className="truncate text-[13px] font-medium text-slate-900">{project.name}</span>
                                                {project.pinned && <StarIcon filled size={11} className="shrink-0 text-amber-400" />}
                                            </span>
                                            <span className="block truncate text-[11px] text-slate-500">
                                                {project.description || `${ROLE_LABELS[project.role]} · 문서 ${project.document_count}개`}
                                            </span>
                                        </span>
                                        {selected && <CheckIcon size={15} className="shrink-0 text-slate-900" />}
                                    </div>
                                </li>
                            );
                        })}
                    </ul>

                    <div className="flex items-center gap-1 border-t border-slate-100 bg-slate-50/70 p-1.5">
                        <Link to="/" onClick={() => setOpen(false)} className="flex-1 rounded-lg px-2.5 py-1.5 text-[13px] font-medium text-slate-600 hover:bg-white hover:text-slate-900">
                            모든 프로젝트 보기
                        </Link>
                        {user?.is_system_admin && (
                            <button
                                type="button"
                                onClick={() => {
                                    setOpen(false);
                                    navigate('/', {state: {createProject: true}});
                                }}
                                className="flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-[13px] font-medium text-slate-700 hover:bg-white hover:text-slate-950"
                            >
                                <PlusIcon size={14} />
                                새 프로젝트
                            </button>
                        )}
                    </div>
                    {shortcut && <p className="border-t border-slate-100 px-3 py-1.5 text-[11px] text-slate-400">{shortcutLabel()}로 어디서나 열 수 있습니다.</p>}
                </div>
            )}
        </div>
    );
}
