// 프로젝트 API 키 관리(프로젝트 관리자): 목록·새 키·폐기. 새 키 원문은 만든 직후 한 번만 보여 준다.
// 키는 Authorization: Bearer 헤더로 문서 조회·업로드, 검색, 답변, 연관 키워드 API에 쓴다.
import {type FormEvent, useCallback, useEffect, useState} from 'react';

import {explain, getJson, sendJson} from '../api';
import type {Project} from '../types';
import {useToast} from './toast';
import {Button, Card, Notice, SelectField, Tag, TextField, formatTime} from './ui';

type ApiKeyRole = 'viewer' | 'member';

interface ApiKey {
    id: string;
    name: string;
    prefix: string;
    role: ApiKeyRole;
    created_at: string;
    expires_at: string | null;
    last_used_at: string | null;
    revoked_at: string | null;
}

interface CreatedApiKey extends ApiKey {
    key: string;
}

const ROLE_TEXT: Record<ApiKeyRole, string> = {viewer: '조회(읽기·검색·답변)', member: '구성원(업로드 포함)'};

// 키 상태를 짧은 말로 만든다: 폐기됨·만료됨·사용 중.
function keyState(key: ApiKey): {label: string; tone: 'slate' | 'amber' | 'green'} {
    if (key.revoked_at) {
        return {label: '폐기됨', tone: 'slate'};
    }
    if (key.expires_at && new Date(key.expires_at) <= new Date()) {
        return {label: '만료됨', tone: 'amber'};
    }
    return {label: '사용 중', tone: 'green'};
}

// 프로젝트 관리자에게 키 목록과 만들기·폐기를 보여 준다. 관리자가 아니면 아무것도 그리지 않는다.
export default function ApiKeysCard({project}: {project: Project}) {
    const toast = useToast();
    const base = `/api/projects/${project.id}/api-keys`;
    const [keys, setKeys] = useState<ApiKey[]>([]);
    const [name, setName] = useState('');
    const [role, setRole] = useState<ApiKeyRole>('viewer');
    const [days, setDays] = useState('90');
    const [created, setCreated] = useState<CreatedApiKey | null>(null);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const isAdmin = project.role === 'admin';

    // 키 목록을 다시 읽는다.
    const load = useCallback(async () => {
        try {
            setKeys(await getJson<ApiKey[]>(base));
        } catch (failure) {
            setError(explain(failure));
        }
    }, [base]);

    useEffect(() => {
        if (isAdmin) {
            load();
        }
    }, [isAdmin, load]);

    if (!isAdmin) {
        return null;
    }

    // 새 키를 만들고 원문을 한 번 보여 준다.
    async function create(event: FormEvent) {
        event.preventDefault();
        setBusy(true);
        setError('');
        try {
            const expires = days === '' ? null : Number(days);
            setCreated(await sendJson<CreatedApiKey>('POST', base, {name: name.trim(), role, expires_in_days: expires}));
            setName('');
            await load();
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setBusy(false);
        }
    }

    // 키를 폐기한다.
    async function revoke(key: ApiKey) {
        setBusy(true);
        try {
            await sendJson<void>('DELETE', `${base}/${key.id}`);
            toast('success', `${key.name} 키를 폐기했습니다.`);
            await load();
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setBusy(false);
        }
    }

    // 새 키 원문을 클립보드에 복사한다.
    async function copy(raw: string) {
        try {
            await navigator.clipboard.writeText(raw);
            toast('success', '키를 복사했습니다.');
        } catch {
            toast('error', '복사하지 못했습니다. 직접 선택해 복사하세요.');
        }
    }

    return (
        <Card title="API 키" description="다른 프로그램이 이 프로젝트의 문서·검색·답변 API나 MCP(이 서버의 /mcp)를 쓸 때 Authorization: Bearer 헤더로 보냅니다. 대화·관리 기능은 쓸 수 없습니다.">
            <div className="space-y-4">
                {created && (
                    <div className="space-y-2 rounded-lg border border-amber-200 bg-amber-50 p-3.5 text-sm">
                        <p className="font-medium text-amber-900">새 키입니다. 이 창을 닫으면 다시 볼 수 없으니 지금 안전한 곳에 저장하세요.</p>
                        <div className="flex flex-wrap items-center gap-2">
                            <code className="min-w-0 flex-1 break-all rounded bg-white px-2 py-1.5 font-mono text-xs text-slate-900">{created.key}</code>
                            <Button size="sm" onClick={() => copy(created.key)}>복사</Button>
                            <Button size="sm" onClick={() => setCreated(null)}>닫기</Button>
                        </div>
                    </div>
                )}
                {project.archived_at === null && (
                    <form onSubmit={create} className="grid gap-3 sm:grid-cols-[1fr_auto_auto_auto] sm:items-end">
                        <TextField label="이름" placeholder="예: 업무 포털 연동" value={name} maxLength={100} onChange={(event) => setName(event.target.value)} required />
                        <SelectField label="권한" value={role} onChange={(event) => setRole(event.target.value as ApiKeyRole)}>
                            <option value="viewer">{ROLE_TEXT.viewer}</option>
                            <option value="member">{ROLE_TEXT.member}</option>
                        </SelectField>
                        <SelectField label="만료" value={days} onChange={(event) => setDays(event.target.value)}>
                            <option value="30">30일</option>
                            <option value="90">90일</option>
                            <option value="365">1년</option>
                            <option value="">만료 없음</option>
                        </SelectField>
                        <Button kind="primary" type="submit" disabled={busy || !name.trim()}>키 만들기</Button>
                    </form>
                )}
                <Notice kind="error">{error}</Notice>
                {keys.length === 0 ? (
                    <p className="text-sm text-slate-500">만든 키가 없습니다.</p>
                ) : (
                    <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200">
                        {keys.map((key) => {
                            const state = keyState(key);
                            return (
                                <li key={key.id} className="flex flex-wrap items-center gap-3 px-3.5 py-2.5 text-sm">
                                    <div className="min-w-0 flex-1">
                                        <p className="flex flex-wrap items-center gap-2 font-medium text-slate-900">
                                            {key.name}
                                            <Tag tone={state.tone}>{state.label}</Tag>
                                            <Tag>{ROLE_TEXT[key.role]}</Tag>
                                        </p>
                                        <p className="mt-0.5 text-xs text-slate-500">
                                            <code className="font-mono">{key.prefix}…</code> · 만든 날 {formatTime(key.created_at)}
                                            {key.expires_at && ` · 만료 ${formatTime(key.expires_at)}`}
                                            {` · 마지막 사용 ${key.last_used_at ? formatTime(key.last_used_at) : '없음'}`}
                                        </p>
                                    </div>
                                    {!key.revoked_at && (
                                        <Button size="sm" kind="danger" disabled={busy} onClick={() => revoke(key)}>폐기</Button>
                                    )}
                                </li>
                            );
                        })}
                    </ul>
                )}
            </div>
        </Card>
    );
}
