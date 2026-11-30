// 로그인 뒤 화면 전체가 함께 쓰는 프로젝트 목록 상태.
// 사이드바(전환기·즐겨찾기)·프로젝트 목록·프로젝트 틀이 같은 목록을 읽고, 만들기·정보 변경·즐겨찾기 뒤
// reload로 한 번에 갱신한다. 목록은 서버(GET /api/projects)에서만 읽고 브라우저 저장소에 두지 않는다.
import {createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useState} from 'react';

import {explain, getJson, sendJson} from './api';
import type {Project} from './types';

interface ProjectsState {
    projects: Project[] | null;
    error: string;
    reload: () => Promise<void>;
    setPinned: (project: Project, pinned: boolean) => Promise<void>;
}

const ProjectsContext = createContext<ProjectsState | null>(null);

// 프로젝트 목록을 읽어 하위 화면에 제공한다. refreshKey가 바뀔 때마다 다시 읽는다(문서 수 등 갱신).
export function ProjectsProvider({refreshKey, children}: {refreshKey: string; children: ReactNode}) {
    const [projects, setProjects] = useState<Project[] | null>(null);
    const [error, setError] = useState('');

    // 목록을 다시 읽는다. 실패하면 이전 목록을 그대로 두고 오류 문구만 바꾼다.
    const reload = useCallback(async () => {
        try {
            const loaded = await getJson<Project[]>('/api/projects');
            setProjects(loaded);
            setError('');
        } catch (failure) {
            setError(explain(failure));
            setProjects((current) => current ?? []);
        }
    }, []);

    // 즐겨찾기를 켜거나 끈다. 화면을 먼저 바꾸고, 실패하면 목록을 다시 읽어 되돌린 뒤 오류를 던진다.
    const setPinned = useCallback(
        async (project: Project, pinned: boolean) => {
            setProjects((current) => current?.map((item) => (item.id === project.id ? {...item, pinned} : item)) ?? null);
            try {
                const method = pinned ? 'PUT' : 'DELETE';
                await sendJson(method, `/api/projects/${project.id}/pin`);
            } catch (failure) {
                await reload();
                throw failure;
            }
        },
        [reload],
    );

    useEffect(() => {
        reload();
    }, [reload, refreshKey]);

    const value = useMemo(() => ({projects, error, reload, setPinned}), [projects, error, reload, setPinned]);
    return <ProjectsContext.Provider value={value}>{children}</ProjectsContext.Provider>;
}

// 프로젝트 목록 상태를 읽는다.
export function useProjects(): ProjectsState {
    const state = useContext(ProjectsContext);
    if (!state) {
        throw new Error('PROJECTS_PROVIDER_MISSING');
    }
    return state;
}

// 즐겨찾기 먼저, 그 안에서는 이름순으로 정렬한 새 배열을 만든다.
export function pinnedFirst(projects: Project[]): Project[] {
    return [...projects].sort((left, right) => {
        if (left.pinned !== right.pinned) {
            return left.pinned ? -1 : 1;
        }
        return left.name.localeCompare(right.name, 'ko');
    });
}
