// 구성원 화면(프로젝트 관리자): 로그인 ID로 구성원 추가, 역할 변경, 빼기(확인 대화상자).
// 프로젝트에는 관리자 구성원이 한 명 이상 남아야 한다(서버가 확인).
import {type FormEvent, useCallback, useEffect, useState} from 'react';

import {explain, getJson, sendJson} from '../api';
import {PlusIcon} from '../components/icons';
import {ConfirmDialog} from '../components/overlay';
import {useToast} from '../components/toast';
import {Avatar, Button, Card, Notice, Pagination, ROLE_LABELS, Td, Th, inputClass, pageOf} from '../components/ui';
import type {Member, ProjectRole} from '../types';
import {projectApi, useProject} from './ProjectLayout';

const MEMBER_PAGE_SIZE = 20;

const ROLES: ProjectRole[] = ['admin', 'member', 'viewer'];
const ROLE_HELP: Record<ProjectRole, string> = {
    admin: '구성원·설정·파일 삭제까지',
    member: '파일 업로드·다시 처리·채팅',
    viewer: '열람·채팅만',
};

// 구성원 목록과 추가·변경·제거 동작을 보여 준다.
export default function MembersPage() {
    const project = useProject();
    const [offset, setOffset] = useState(0);
    const toast = useToast();
    const base = `${projectApi(project)}/members`;
    const [members, setMembers] = useState<Member[]>([]);
    const [login, setLogin] = useState('');
    const [role, setRole] = useState<ProjectRole>('member');
    const [error, setError] = useState('');
    const [removing, setRemoving] = useState<Member | null>(null);

    // 구성원 목록을 다시 읽는다.
    const load = useCallback(async () => {
        try {
            setMembers(await getJson<Member[]>(base));
        } catch (failure) {
            setError(explain(failure));
        }
    }, [base]);

    useEffect(() => {
        load();
    }, [load]);

    // 요청을 보내고 결과를 알린 뒤 목록을 다시 읽는다. 성공하면 참이다.
    async function act(method: string, path: string, body: unknown, done: string): Promise<boolean> {
        try {
            await sendJson(method, path, body);
            setError('');
            toast('success', done);
            await load();
            return true;
        } catch (failure) {
            setError(explain(failure));
            return false;
        }
    }

    // 로그인 ID와 역할로 구성원을 더한다.
    async function add(event: FormEvent) {
        event.preventDefault();
        if (await act('POST', base, {login: login.trim(), role}, `${login.trim()}을(를) ${ROLE_LABELS[role]}(으)로 추가했습니다.`)) {
            setLogin('');
        }
    }

    // 확인 대화상자에서 고른 구성원을 뺀다.
    function remove() {
        const member = removing;
        setRemoving(null);
        if (member) {
            act('DELETE', `${base}/${member.user_id}`, undefined, `${member.display_name}을(를) 프로젝트에서 제거했습니다.`);
        }
    }

    return (
        <div className="grid gap-6 xl:grid-cols-[22rem_minmax(0,1fr)]">
            <ConfirmDialog
                open={removing !== null}
                title="구성원을 제거할까요?"
                description={`${removing?.display_name ?? ''}(${removing?.login ?? ''})은(는) 이 프로젝트의 파일·채팅에 더 접근할 수 없습니다. 계정은 그대로 남습니다.`}
                confirmLabel="제거"
                danger
                onConfirm={remove}
                onClose={() => setRemoving(null)}
            />
            <Card title="구성원 추가" description="시스템 관리자가 만든 계정을 로그인 ID로 추가합니다." className="self-start">
                <form onSubmit={add} className="space-y-4">
                    <label className="block text-sm">
                        <span className="mb-1.5 block font-medium text-slate-700">로그인 ID</span>
                        <input className={inputClass} placeholder="예: hong.gildong" autoComplete="off" value={login} onChange={(event) => setLogin(event.target.value)} required />
                    </label>
                    <fieldset className="space-y-2">
                        <legend className="mb-1.5 text-sm font-medium text-slate-700">역할</legend>
                        {ROLES.map((value) => (
                            <label
                                key={value}
                                className={`flex cursor-pointer items-start gap-2.5 rounded-lg border p-2.5 text-sm transition ${role === value ? 'border-slate-800 bg-slate-50' : 'border-slate-200 hover:bg-slate-50'}`}
                            >
                                <input type="radio" name="role" className="mt-0.5 cursor-pointer accent-slate-900" checked={role === value} onChange={() => setRole(value)} />
                                <span>
                                    <span className="block font-medium text-slate-800">{ROLE_LABELS[value]}</span>
                                    <span className="block text-xs text-slate-500">{ROLE_HELP[value]}</span>
                                </span>
                            </label>
                        ))}
                    </fieldset>
                    <Button kind="primary" type="submit" icon={<PlusIcon size={16} />} disabled={!login.trim()} className="w-full">추가</Button>
                </form>
            </Card>
            <div className="space-y-4">
                <Notice kind="error">{error}</Notice>
                <Card padded={false} title={`구성원 ${members.length}명`}>
                    <table className="w-full">
                        <thead>
                            <tr><Th>사용자</Th><Th>역할</Th><Th className="text-right">작업</Th></tr>
                        </thead>
                        <tbody>
                            {pageOf(members, offset, MEMBER_PAGE_SIZE).map((member) => (
                                <tr key={member.user_id} className="transition-colors hover:bg-slate-50/70">
                                    <Td>
                                        <div className="flex items-center gap-3">
                                            <Avatar name={member.display_name} size="sm" />
                                            <div className="leading-tight">
                                                <p className="font-medium text-slate-900">
                                                    {member.display_name}
                                                    {!member.is_active && <span className="ml-1.5 text-xs font-normal text-red-600">비활성</span>}
                                                </p>
                                                <p className="font-mono text-xs text-slate-500">{member.login}</p>
                                            </div>
                                        </div>
                                    </Td>
                                    <Td>
                                        <select
                                            aria-label={`${member.login} 역할`}
                                            value={member.role}
                                            onChange={(event) => act('PATCH', `${base}/${member.user_id}`, {role: event.target.value}, `${member.display_name}의 역할을 바꿨습니다.`)}
                                            className={`${inputClass} w-32 cursor-pointer py-1.5`}
                                        >
                                            {ROLES.map((value) => (
                                                <option key={value} value={value}>{ROLE_LABELS[value]}</option>
                                            ))}
                                        </select>
                                    </Td>
                                    <Td className="text-right">
                                        <Button size="sm" kind="danger" onClick={() => setRemoving(member)}>제거</Button>
                                    </Td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                    <Pagination total={members.length} offset={offset} limit={MEMBER_PAGE_SIZE} onChange={setOffset} unit="명" />
                </Card>
            </div>
        </div>
    );
}
