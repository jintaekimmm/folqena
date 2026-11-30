// 로그인 상태(현재 사용자)를 앱 전체에 제공한다. 시작할 때 세션을 확인하고, 로그인·로그아웃 시
// CSRF 토큰을 메모리에 바꿔 넣는다. 401을 받으면 사용자 정보를 지워 로그인 화면으로 보낸다.
import {createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useState} from 'react';

import {ApiError, getJson, onUnauthorized, sendJson, setCsrfToken} from './api';
import type {CurrentUser, SessionView} from './types';

interface AuthState {
    user: CurrentUser | null;
    checking: boolean;
    login: (login: string, password: string) => Promise<void>;
    logout: () => Promise<void>;
    updateProfile: (displayName: string) => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);

// 세션 확인 결과와 로그인·로그아웃 동작을 하위 화면에 제공한다.
export function AuthProvider({children}: {children: ReactNode}) {
    const [user, setUser] = useState<CurrentUser | null>(null);
    const [checking, setChecking] = useState(true);

    // 받은 세션 정보를 화면 상태와 CSRF 토큰에 반영한다.
    const applySession = useCallback((session: SessionView | null) => {
        setCsrfToken(session?.csrf_token ?? null);
        setUser(session?.user ?? null);
    }, []);

    useEffect(() => {
        // 401을 받으면 사용자 정보를 지워 로그인 화면이 보이게 한다.
        onUnauthorized(() => applySession(null));

        // 시작할 때 기존 세션 쿠키가 유효한지 확인한다.
        async function checkSession() {
            try {
                applySession(await getJson<SessionView>('/api/auth/me'));
            } catch (error) {
                if (!(error instanceof ApiError && error.status === 401)) {
                    console.warn('SESSION_CHECK_FAILED');
                }
                applySession(null);
            } finally {
                setChecking(false);
            }
        }

        checkSession();
        return () => onUnauthorized(null);
    }, [applySession]);

    // 로그인 ID·비밀번호로 로그인한다. 실패하면 ApiError를 던진다.
    const login = useCallback(
        async (loginId: string, password: string) => {
            applySession(await sendJson<SessionView>('POST', '/api/auth/login', {login: loginId, password}));
        },
        [applySession],
    );

    // 로그아웃한다. 서버 요청이 실패해도 화면 상태는 지운다.
    const logout = useCallback(async () => {
        try {
            await sendJson('POST', '/api/auth/logout');
        } finally {
            applySession(null);
        }
    }, [applySession]);

    // 본인 표시 이름을 바꾸고 받은 세션 정보로 화면 상태를 갱신한다. 실패하면 ApiError를 던진다.
    const updateProfile = useCallback(
        async (displayName: string) => {
            applySession(await sendJson<SessionView>('PATCH', '/api/auth/me', {display_name: displayName}));
        },
        [applySession],
    );

    const value = useMemo(() => ({user, checking, login, logout, updateProfile}), [user, checking, login, logout, updateProfile]);
    return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// 로그인 상태를 읽는다. AuthProvider 밖에서 부르면 오류다.
export function useAuth(): AuthState {
    const state = useContext(AuthContext);
    if (!state) {
        throw new Error('AUTH_PROVIDER_MISSING');
    }
    return state;
}
