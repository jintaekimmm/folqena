// 로그인 화면. 왼쪽은 제품 소개(앱 사이드바와 같은 옅은 회색), 오른쪽은 로그인 양식. 실패 사유(틀림·잠김)를 고정 코드와 함께 보여 준다.
import {type FormEvent, type ReactNode, useState} from 'react';

import {explain} from '../api';
import {useAuth} from '../auth';
import {ChatIcon, FileIcon, SearchIcon} from '../components/icons';
import Logo from '../components/Logo';
import {Button, Notice, TextField} from '../components/ui';

// 소개 문구 한 줄(아이콘·제목·설명). 앱 사이드바처럼 흰 상자 아이콘과 회색 글자만 쓴다.
function Feature({icon, title, children}: {icon: ReactNode; title: string; children: string}) {
    return (
        <li className="flex gap-3">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-white text-slate-600 shadow-card">{icon}</span>
            <span>
                <span className="block text-[13.5px] font-medium text-slate-900">{title}</span>
                <span className="mt-0.5 block text-[13px] text-slate-500">{children}</span>
            </span>
        </li>
    );
}

// 로그인 ID·비밀번호를 받아 로그인한다.
export default function LoginPage() {
    const {login} = useAuth();
    const [loginId, setLoginId] = useState('');
    const [password, setPassword] = useState('');
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);

    // 입력을 보내고, 실패하면 안내를 보여 준다. 비밀번호 칸은 실패 뒤 비운다.
    async function submit(event: FormEvent) {
        event.preventDefault();
        setBusy(true);
        setError('');
        try {
            await login(loginId.trim(), password);
        } catch (failure) {
            setError(explain(failure));
            setPassword('');
        } finally {
            setBusy(false);
        }
    }

    // 앱 화면과 같은 구성: 왼쪽은 사이드바와 같은 옅은 회색(canvas) 소개, 오른쪽은 흰 바탕 양식.
    return (
        <div className="grid min-h-screen bg-white lg:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
            <section className="hidden border-r border-slate-200 bg-canvas px-12 py-10 lg:flex lg:flex-col">
                <div className="flex items-center gap-2">
                    <Logo size={26} />
                    <span className="text-[15px] font-semibold tracking-tight text-slate-900">Folqena</span>
                </div>
                <div className="my-auto max-w-md space-y-8">
                    <h1 className="text-[26px] leading-snug font-semibold tracking-[-0.025em] text-slate-900">
                        문서를 올리고 물어보세요.
                        <br />
                        출처와 함께 답합니다.
                    </h1>
                    <ul className="space-y-5">
                        <Feature icon={<FileIcon />} title="문서 분석">PDF·스캔 이미지·Office 파일에서 글자와 표를 추출합니다.</Feature>
                        <Feature icon={<SearchIcon />} title="근거 검색">한국어·영어 문서를 키워드와 뜻으로 함께 찾습니다.</Feature>
                        <Feature icon={<ChatIcon />} title="출처 있는 답변">답변마다 어느 문서의 어느 부분인지 함께 보여 줍니다.</Feature>
                    </ul>
                </div>
            </section>
            <section className="flex items-center justify-center px-6 py-12">
                <form onSubmit={submit} className="w-full max-w-[22rem] space-y-5">
                    <div className="flex items-center gap-2 lg:hidden">
                        <Logo size={26} />
                        <span className="text-[15px] font-semibold tracking-tight text-slate-900">Folqena</span>
                    </div>
                    <div>
                        <h2 className="text-xl font-semibold tracking-[-0.02em] text-slate-900">로그인</h2>
                        <p className="mt-1 text-[13px] text-slate-500">계정이 없거나 비밀번호를 잊었으면 시스템 관리자에게 문의하세요.</p>
                    </div>
                    <TextField label="로그인 ID" name="login" placeholder="예: hong.gildong" autoComplete="username" value={loginId} onChange={(event) => setLoginId(event.target.value)} required autoFocus />
                    <TextField label="비밀번호" name="password" placeholder="비밀번호 입력" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} required />
                    <Notice kind="error">{error}</Notice>
                    <Button kind="primary" type="submit" disabled={busy} className="h-9 w-full">
                        {busy ? '확인 중…' : '로그인'}
                    </Button>
                </form>
            </section>
        </div>
    );
}
