// 로그인 뒤 공통 틀: 왼쪽 사이드바와 본문 영역.
// 사이드바는 위에서부터 프로젝트 전환기, 지금 프로젝트의 메뉴, 즐겨찾기, 시스템 관리, 계정 순이다.
// 프로젝트가 많아도 사이드바에는 즐겨찾기한 것만 두고, 나머지는 전환기 검색이나 프로젝트 목록 화면에서 찾는다.
// 좁은 화면에서는 위쪽 막대의 메뉴 버튼으로 같은 사이드바를 서랍으로 연다.
import {createContext, type ReactNode, useContext, useEffect, useState} from 'react';
import {Link, NavLink, Outlet, useLocation, useMatch} from 'react-router';

import {useAuth} from '../auth';
import {ProjectsProvider, useProjects} from '../projects';
import type {Project} from '../types';
import {ChartIcon, ChatIcon, ChipIcon, CloseIcon, FileIcon, FolderIcon, HomeIcon, type IconProps, LogoutIcon, MenuIcon, PulseIcon, SearchIcon, SettingsIcon, ShieldIcon, TagIcon, UserIcon, UsersIcon} from './icons';
import Logo from './Logo';
import {ProjectIcon} from './ProjectIcon';
import ProjectSwitcher from './ProjectSwitcher';
import {Avatar} from './ui';

const MAX_SIDEBAR_PINS = 8;

// 사이드바 링크 하나. 현재 위치면 옅은 회색 바탕에 글자·아이콘을 진하게 그린다.
// count가 있으면 오른쪽에 작은 숫자를 붙인다(링크 이름에는 넣지 않는다).
function SideLink({to, icon: Icon, end = false, active, count, children}: {
    to: string;
    icon: (props: IconProps) => ReactNode;
    end?: boolean;
    active?: boolean;
    count?: number | null;
    children: ReactNode;
}) {
    // NavLink가 계산한 현재 위치(또는 호출자가 정한 active)로 모양을 정한다.
    function linkClass({isActive}: {isActive: boolean}): string {
        const current = active ?? isActive;
        const base = 'group flex items-center gap-3 rounded-md px-2.5 py-2 text-[14px] font-medium transition-colors';
        if (current) {
            return `${base} bg-slate-900/[.06] text-slate-950`;
        }
        return `${base} text-slate-600 hover:bg-slate-900/[.04] hover:text-slate-900`;
    }

    return (
        <NavLink to={to} end={end} className={linkClass}>
            {({isActive}) => {
                const current = active ?? isActive;
                return (
                    <>
                        <span className={current ? 'text-slate-900' : 'text-slate-400 group-hover:text-slate-600'}>
                            <Icon size={18} weight={current ? 'bold' : 'regular'} />
                        </span>
                        <span className="min-w-0 flex-1 truncate">{children}</span>
                        {count !== undefined && count !== null && (
                            <span aria-hidden="true" className="text-[12px] font-normal text-slate-400 tabular-nums">{count}</span>
                        )}
                    </>
                );
            }}
        </NavLink>
    );
}

// 사이드바 묶음 제목과 링크들. 제목 오른쪽에 보조 링크를 둘 수 있다.
function SideSection({title, aside, label, children}: {title: string; aside?: ReactNode; label?: string; children: ReactNode}) {
    return (
        <nav aria-label={label ?? title}>
            <div className="flex items-center justify-between px-2.5 pb-2">
                <p className="text-[12px] font-medium text-slate-400">{title}</p>
                {aside}
            </div>
            <div className="space-y-0.5">{children}</div>
        </nav>
    );
}

// 로고와 제품 이름.
export function Brand() {
    return (
        <Link to="/" className="flex items-center gap-2">
            <Logo size={24} />
            <span className="text-[15px] font-semibold tracking-tight text-slate-900">Folqena</span>
        </Link>
    );
}

// 지금 프로젝트 안 메뉴. 구성원·사용량은 프로젝트 관리자에게만 보인다.
function ProjectMenu({project}: {project: Project}) {
    const base = `/projects/${project.id}`;
    const isAdmin = project.role === 'admin';

    return (
        <SideSection title="프로젝트" label="프로젝트 메뉴">
            <SideLink to={base} end icon={HomeIcon}>개요</SideLink>
            <SideLink to={`${base}/files`} icon={FileIcon} count={project.document_count}>파일</SideLink>
            <SideLink to={`${base}/chat`} icon={ChatIcon}>채팅</SideLink>
            <SideLink to={`${base}/keywords`} icon={TagIcon}>연관 키워드</SideLink>
            {isAdmin && <SideLink to={`${base}/search`} icon={SearchIcon}>검색 확인</SideLink>}
            {isAdmin && <SideLink to={`${base}/members`} icon={UsersIcon} count={project.member_count}>구성원</SideLink>}
            {isAdmin && <SideLink to={`${base}/usage`} icon={ChartIcon}>사용량</SideLink>}
            <SideLink to={`${base}/settings`} icon={SettingsIcon}>설정</SideLink>
        </SideSection>
    );
}

// 즐겨찾기한 프로젝트 바로가기. 너무 많으면 앞의 몇 개만 두고 목록 화면으로 보낸다.
function PinnedProjects({projects, currentId}: {projects: Project[]; currentId: string | null}) {
    const pinned = projects.filter((project) => project.pinned).sort((left, right) => left.name.localeCompare(right.name, 'ko'));
    const shown = pinned.slice(0, MAX_SIDEBAR_PINS);
    const hiddenCount = pinned.length - shown.length;

    return (
        <SideSection title="즐겨찾기">
            {pinned.length === 0 && (
                <p className="px-2.5 py-1 text-[12.5px] leading-relaxed text-slate-400">프로젝트 목록에서 ☆를 눌러 자주 쓰는 프로젝트를 고정하세요.</p>
            )}
            {shown.map((project) => {
                const current = project.id === currentId;
                return (
                    <NavLink
                        key={project.id}
                        to={`/projects/${project.id}`}
                        className={`flex items-center gap-3 rounded-md px-2.5 py-2 text-[14px] font-medium transition-colors ${
                            current ? 'bg-slate-900/[.06] text-slate-950' : 'text-slate-600 hover:bg-slate-900/[.04] hover:text-slate-900'
                        }`}
                    >
                        <ProjectIcon icon={project.icon} color={project.color} size="xs" />
                        <span className="truncate">{project.name}</span>
                    </NavLink>
                );
            })}
            {hiddenCount > 0 && (
                <Link to="/" className="block px-2 py-1 text-[12px] font-medium text-slate-500 hover:text-slate-800">
                    {hiddenCount}개 더 보기
                </Link>
            )}
        </SideSection>
    );
}

// 사이드바 아래쪽 계정 표시와 내 계정·로그아웃 버튼.
function AccountBox() {
    const {user, logout} = useAuth();

    return (
        <div className="flex items-center gap-2.5 border-t border-slate-200 px-4 py-3">
            {user && <Avatar name={user.display_name} size="sm" />}
            <div className="min-w-0 flex-1 leading-tight">
                <p className="truncate text-[14px] font-semibold text-slate-800">{user?.display_name}</p>
                <p className="truncate text-[12px] text-slate-500">{user?.is_system_admin ? '시스템 관리자' : user?.login}</p>
            </div>
            <NavLink to="/account" aria-label="내 계정" title="내 계정" className="rounded-md p-1.5 text-slate-400 transition hover:bg-slate-100 hover:text-slate-700">
                <UserIcon size={16} />
            </NavLink>
            <button
                type="button"
                onClick={() => logout()}
                aria-label="로그아웃"
                title="로그아웃"
                className="rounded-md p-1.5 text-slate-400 transition hover:bg-red-50 hover:text-red-600"
            >
                <LogoutIcon size={16} />
            </button>
        </div>
    );
}

// 사이드바 내용. shortcut이 참인 사이드바(넓은 화면용)만 ⌘K 단축키를 받는다.
function Sidebar({currentId, shortcut}: {currentId: string | null; shortcut: boolean}) {
    const {user} = useAuth();
    const {projects} = useProjects();
    const current = projects?.find((project) => project.id === currentId) ?? null;

    return (
        <div className="flex h-full flex-col">
            <div className="space-y-3 px-3 pt-4 pb-3">
                <div className="px-1">
                    <Brand />
                </div>
                <ProjectSwitcher currentId={currentId} shortcut={shortcut} />
            </div>
            <div className="flex-1 space-y-6 overflow-y-auto px-3 pt-2 pb-4">
                {current && <ProjectMenu project={current} />}
                <SideSection title="작업 공간" label="작업 공간 메뉴">
                    <SideLink to="/" end icon={FolderIcon} count={projects?.length ?? null}>모든 프로젝트</SideLink>
                </SideSection>
                {projects && <PinnedProjects projects={projects} currentId={currentId} />}
                {user?.is_system_admin && (
                    <SideSection title="시스템 관리">
                        <SideLink to="/admin/users" icon={UsersIcon}>사용자</SideLink>
                        <SideLink to="/admin/models" icon={ChipIcon}>답변 모델</SideLink>
                        <SideLink to="/admin/settings" icon={SettingsIcon}>시스템 설정</SideLink>
                        <SideLink to="/admin/status" icon={PulseIcon}>시스템 상태</SideLink>
                        <SideLink to="/admin/audit" icon={ShieldIcon}>감사 기록</SideLink>
                    </SideSection>
                )}
            </div>
            <AccountBox />
        </div>
    );
}

// 앱 메뉴(사이드바) 덮개를 여는 함수. 앱 메뉴를 접어 두는 채팅 화면이 자기 메뉴 버튼에서 쓴다.
const AppMenuContext = createContext<() => void>(() => undefined);

// 앱 메뉴 덮개를 여는 함수를 돌려준다.
export function useOpenAppMenu(): () => void {
    return useContext(AppMenuContext);
}

// 사이드바와 하위 화면을 그린다. 프로젝트 목록은 경로가 바뀔 때마다 다시 읽는다(문서 수·새 프로젝트 반영).
// 채팅 화면에서는 메뉴 줄이 두 개가 되지 않도록 앱 메뉴를 접고, 채팅 화면의 메뉴 버튼으로 덮개를 연다.
export default function Layout() {
    const location = useLocation();
    const projectMatch = useMatch('/projects/:projectId/*');
    const currentId = projectMatch?.params.projectId ?? null;
    // 채팅은 다른 AI 채팅처럼 본문 여백 없이 창 높이를 꽉 채운다(스크롤은 채팅 화면 안에서 한다).
    const fullBleed = useMatch('/projects/:projectId/chat/*') !== null;
    const [menuOpen, setMenuOpen] = useState(false);

    useEffect(() => {
        setMenuOpen(false);
    }, [location.pathname]);

    return (
        <ProjectsProvider refreshKey={location.pathname}>
            <div className={fullBleed ? 'min-h-screen' : 'min-h-screen lg:pl-64'}>
                {!fullBleed && (
                    <aside className="fixed inset-y-0 left-0 z-30 hidden w-64 border-r border-slate-200 bg-canvas lg:block">
                        <Sidebar currentId={currentId} shortcut />
                    </aside>
                )}
                {/* 앱 메뉴 덮개: 늘 그려 두고 열림 여부로 배경 투명도와 패널 위치를 바꿔 천천히 열고 닫는다.
                    닫혀 있을 때는 inert로 초점·클릭을 받지 않는다. */}
                <div className={`fixed inset-0 z-40 ${fullBleed ? '' : 'lg:hidden'} ${menuOpen ? '' : 'pointer-events-none'}`} inert={!menuOpen}>
                    <button
                        type="button"
                        aria-label="메뉴 닫기"
                        tabIndex={-1}
                        className={`absolute inset-0 cursor-default bg-slate-900/30 transition-opacity duration-[350ms] ease-[cubic-bezier(0.4,0,0.2,1)] motion-reduce:transition-none ${menuOpen ? 'opacity-100' : 'opacity-0'}`}
                        onClick={() => setMenuOpen(false)}
                    />
                    <aside
                        className={`absolute inset-y-0 left-0 w-72 bg-canvas transition-[translate,box-shadow] duration-[350ms] ease-[cubic-bezier(0.4,0,0.2,1)] motion-reduce:transition-none ${menuOpen ? 'translate-x-0 shadow-xl' : '-translate-x-full shadow-none'}`}
                    >
                        <button type="button" aria-label="메뉴 닫기" onClick={() => setMenuOpen(false)} className="absolute top-4 right-3 rounded-md p-1 text-slate-400 hover:bg-slate-200">
                            <CloseIcon size={18} />
                        </button>
                        <Sidebar currentId={currentId} shortcut={false} />
                    </aside>
                </div>
                <header className="sticky top-0 z-20 flex h-12 items-center gap-3 border-b border-slate-200 bg-white/90 px-4 backdrop-blur lg:hidden">
                    <button type="button" aria-label="메뉴 열기" onClick={() => setMenuOpen(true)} className="rounded-md p-1.5 text-slate-600 hover:bg-slate-100">
                        <MenuIcon />
                    </button>
                    <Brand />
                </header>
                {fullBleed ? (
                    <main className="h-[calc(100dvh-3rem)] overflow-hidden bg-white lg:h-dvh">
                        <AppMenuContext.Provider value={() => setMenuOpen(true)}>
                            <Outlet />
                        </AppMenuContext.Provider>
                    </main>
                ) : (
                    <main className="min-h-screen bg-white">
                        <div className="mx-auto max-w-[88rem] px-4 py-6 sm:px-6 lg:px-10 lg:py-8">
                            <Outlet />
                        </div>
                    </main>
                )}
            </div>
        </ProjectsProvider>
    );
}
