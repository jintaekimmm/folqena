// 사용자 관리 화면(시스템 관리자): 계정 만들기(대화상자), 관리자 지정·해제, 비활성화, 비밀번호 재설정(잠금 해제).
import {type FormEvent, useCallback, useEffect, useState} from 'react';

import {explain, getJson, sendJson} from '../../api';
import {PlusIcon, SearchIcon, UsersIcon} from '../../components/icons';
import {ConfirmDialog, Modal} from '../../components/overlay';
import {useToast} from '../../components/toast';
import {Avatar, Button, Card, EmptyState, Notice, PageHeader, Tag, Td, TextField, Th, compactSelectClass, formatTime, pageOf, Pagination} from '../../components/ui';
import type {AdminUser} from '../../types';

const EMPTY_FORM = {login: '', displayName: '', password: '', isAdmin: false};
const USER_PAGE_SIZE = 20;

type UserFilter = 'all' | 'active' | 'inactive' | 'admin' | 'locked';

// 상태 거르기 하나가 사용자에게 맞는지 판단한다.
function matchesStatus(user: AdminUser, status: UserFilter): boolean {
    if (status === 'active') {
        return user.is_active;
    }
    if (status === 'inactive') {
        return !user.is_active;
    }
    if (status === 'admin') {
        return user.is_system_admin;
    }
    if (status === 'locked') {
        return user.locked;
    }
    return true;
}

// 이름·로그인 ID 검색어와 상태로 계정을 거른다.
function filterUsers(users: AdminUser[], query: string, status: UserFilter): AdminUser[] {
    const needle = query.trim().toLocaleLowerCase('ko');
    return users.filter((user) => {
        const text = `${user.display_name}\n${user.login}`.toLocaleLowerCase('ko');
        return matchesStatus(user, status) && (!needle || text.includes(needle));
    });
}

// 계정 목록과 관리 동작을 보여 준다.
export default function UsersPage() {
    const toast = useToast();
    const [users, setUsers] = useState<AdminUser[]>([]);
    const [error, setError] = useState('');
    const [creating, setCreating] = useState(false);
    const [form, setForm] = useState(EMPTY_FORM);
    const [formError, setFormError] = useState('');
    const [resetting, setResetting] = useState<AdminUser | null>(null);
    const [newPassword, setNewPassword] = useState('');
    const [toggling, setToggling] = useState<AdminUser | null>(null);
    const [query, setQuery] = useState('');
    const [status, setStatus] = useState<UserFilter>('all');
    const [offset, setOffset] = useState(0);

    // 검색어·상태 거르기가 바뀌면 첫 쪽부터 본다.
    useEffect(() => {
        setOffset(0);
    }, [query, status]);

    // 계정 목록을 다시 읽는다.
    const load = useCallback(async () => {
        try {
            setUsers(await getJson<AdminUser[]>('/api/admin/users'));
        } catch (failure) {
            setError(explain(failure));
        }
    }, []);

    useEffect(() => {
        load();
    }, [load]);

    // 요청을 보내고 결과를 알린 뒤 목록을 다시 읽는다. 실패하면 오류 문구를 돌려준다.
    async function act(method: string, path: string, body: unknown, done: string): Promise<string | null> {
        try {
            await sendJson(method, path, body);
            toast('success', done);
            await load();
            return null;
        } catch (failure) {
            return explain(failure);
        }
    }

    // 계정 만들기 대화상자를 빈 입력으로 연다.
    function openCreate() {
        setFormError('');
        setForm(EMPTY_FORM);
        setCreating(true);
    }

    // 비밀번호 재설정 대화상자를 연다.
    function openReset(user: AdminUser) {
        setFormError('');
        setNewPassword('');
        setResetting(user);
    }

    // 새 계정을 만든다. 초기 비밀번호는 사용자에게 따로 전달한다.
    async function create(event: FormEvent) {
        event.preventDefault();
        const body = {login: form.login.trim(), display_name: form.displayName.trim(), password: form.password, is_system_admin: form.isAdmin};
        const failure = await act('POST', '/api/admin/users', body, `${body.login} 계정을 만들었습니다. 초기 비밀번호를 사용자에게 따로 전달하세요.`);
        setFormError(failure ?? '');
        if (!failure) {
            setCreating(false);
            setForm(EMPTY_FORM);
        }
    }

    // 고른 계정의 비밀번호를 재설정한다(잠금 해제, 그 사용자의 로그인은 모두 끝남).
    async function resetPassword(event: FormEvent) {
        event.preventDefault();
        if (!resetting) {
            return;
        }
        const failure = await act('POST', `/api/admin/users/${resetting.id}/password`, {password: newPassword}, `${resetting.login} 비밀번호를 재설정했습니다.`);
        setFormError(failure ?? '');
        if (!failure) {
            setResetting(null);
            setNewPassword('');
        }
    }

    // 확인 대화상자에서 고른 계정의 활성 여부를 바꾼다.
    async function toggleActive() {
        const user = toggling;
        setToggling(null);
        if (!user) {
            return;
        }
        const failure = await act('PATCH', `/api/admin/users/${user.id}`, {is_active: !user.is_active}, user.is_active ? `${user.login}을(를) 비활성화했습니다.` : `${user.login}을(를) 다시 활성화했습니다.`);
        if (failure) {
            toast('error', failure);
        }
    }

    // 관리자 지정·해제를 바꾼다.
    async function toggleAdmin(user: AdminUser) {
        const failure = await act('PATCH', `/api/admin/users/${user.id}`, {is_system_admin: !user.is_system_admin}, '시스템 관리자 여부를 바꿨습니다.');
        if (failure) {
            toast('error', failure);
        }
    }

    const shown = filterUsers(users, query, status);
    const pagination = <Pagination total={shown.length} offset={offset} limit={USER_PAGE_SIZE} onChange={setOffset} />;
    const filtering = query.trim() !== '' || status !== 'all';

    return (
        <div className="space-y-6">
            <PageHeader
                title="사용자"
                description="계정을 만들고 활성·관리자 여부와 비밀번호를 관리합니다. 프로젝트 권한은 각 프로젝트의 구성원 탭에서 정합니다."
                actions={<Button kind="primary" icon={<PlusIcon size={16} />} onClick={openCreate}>사용자 추가</Button>}
            />
            <Notice kind="error">{error}</Notice>
            <Modal
                open={creating}
                title="사용자 추가"
                description="만든 계정의 초기 비밀번호는 사용자에게 따로 안전하게 전달하세요."
                onClose={() => setCreating(false)}
                footer={
                    <>
                            <Button onClick={() => setCreating(false)}>취소</Button>
                            <Button kind="primary" type="submit" form="create-user">만들기</Button>
                    </>
                }
            >
                <form id="create-user" onSubmit={create} className="space-y-3">
                    <TextField label="로그인 ID" placeholder="예: hong.gildong" hint="영문 소문자·숫자·. _ - 3~64자" autoComplete="off" value={form.login} onChange={(event) => setForm({...form, login: event.target.value})} required />
                    <TextField label="이름" placeholder="예: 홍길동" value={form.displayName} onChange={(event) => setForm({...form, displayName: event.target.value})} required />
                    <TextField label="초기 비밀번호" type="password" placeholder="12자 이상" autoComplete="new-password" value={form.password} onChange={(event) => setForm({...form, password: event.target.value})} required />
                    <label className="flex cursor-pointer items-center gap-2 text-sm text-slate-700">
                        <input type="checkbox" className="h-4 w-4 cursor-pointer accent-slate-900" checked={form.isAdmin} onChange={(event) => setForm({...form, isAdmin: event.target.checked})} />
                        시스템 관리자로 지정
                    </label>
                    <Notice kind="error">{formError}</Notice>
                </form>
            </Modal>
            <Modal
                open={resetting !== null}
                title="비밀번호 재설정"
                description={`${resetting?.display_name ?? ''}(${resetting?.login ?? ''})의 새 비밀번호를 정합니다. 잠금이 풀리고 그 사용자의 로그인은 모두 끝납니다.`}
                onClose={() => setResetting(null)}
                footer={
                    <>
                        <Button onClick={() => setResetting(null)}>취소</Button>
                        <Button kind="primary" type="submit" form="reset-password">재설정</Button>
                    </>
                }
            >
                <form id="reset-password" onSubmit={resetPassword} className="space-y-3">
                    <TextField label="새 비밀번호" type="password" placeholder="12자 이상" autoComplete="new-password" value={newPassword} onChange={(event) => setNewPassword(event.target.value)} required autoFocus />
                    <Notice kind="error">{formError}</Notice>
                </form>
            </Modal>
            <ConfirmDialog
                open={toggling !== null}
                title={toggling?.is_active ? '계정을 비활성화할까요?' : '계정을 다시 활성화할까요?'}
                description={toggling?.is_active ? `${toggling.login}은(는) 바로 로그아웃되고 다시 로그인할 수 없습니다.` : `${toggling?.login ?? ''}이(가) 다시 로그인할 수 있습니다.`}
                confirmLabel={toggling?.is_active ? '비활성화' : '활성화'}
                danger={toggling?.is_active}
                onConfirm={toggleActive}
                onClose={() => setToggling(null)}
            />
            <Card
                padded={false}
                title={filtering ? `계정 ${users.length}개 중 ${shown.length}개` : `계정 ${users.length}개`}
                actions={
                    <>
                        <label className="relative">
                            <span className="sr-only">사용자 찾기</span>
                            <SearchIcon size={15} className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-slate-400" />
                            <input type="search" value={query} maxLength={64} onChange={(event) => setQuery(event.target.value)} placeholder="이름·로그인 ID" className={`${compactSelectClass} w-48 pl-8`} />
                        </label>
                        <select aria-label="상태 필터" value={status} onChange={(event) => setStatus(event.target.value as UserFilter)} className={compactSelectClass}>
                            <option value="all">모든 상태</option>
                            <option value="active">활성</option>
                            <option value="inactive">비활성</option>
                            <option value="admin">시스템 관리자</option>
                            <option value="locked">잠김</option>
                        </select>
                    </>
                }
            >
                {users.length > 0 && shown.length === 0 && <p className="px-5 py-8 text-center text-[13px] text-slate-500">조건에 맞는 계정이 없습니다.</p>}
                {users.length === 0 && !error ? (
                    <EmptyState icon={<UsersIcon size={22} />} title="계정이 없습니다" />
                ) : (
                    <>
                    <div className="overflow-x-auto">
                        <table className="w-full">
                            <thead>
                                <tr><Th>사용자</Th><Th>상태</Th><Th className="hidden md:table-cell">만든 날</Th><Th className="text-right">작업</Th></tr>
                            </thead>
                            <tbody>
                                {pageOf(shown, offset, USER_PAGE_SIZE).map((user) => (
                                    <tr key={user.id} className="transition-colors hover:bg-slate-50/70">
                                        <Td>
                                            <div className="flex items-center gap-3">
                                                <Avatar name={user.display_name} size="sm" />
                                                <div className="leading-tight">
                                                    <p className="font-medium text-slate-900">{user.display_name}</p>
                                                    <p className="font-mono text-xs text-slate-500">{user.login}</p>
                                                </div>
                                            </div>
                                        </Td>
                                        <Td>
                                            <div className="flex flex-wrap gap-1">
                                                {user.is_active ? <Tag tone="green">활성</Tag> : <Tag>비활성</Tag>}
                                                {user.is_system_admin && <Tag>시스템 관리자</Tag>}
                                                {user.locked && <Tag tone="amber">잠김</Tag>}
                                            </div>
                                        </Td>
                                        <Td className="hidden whitespace-nowrap text-slate-500 md:table-cell">{formatTime(user.created_at)}</Td>
                                        <Td>
                                            <div className="flex flex-wrap justify-end gap-1.5">
                                                <Button size="sm" onClick={() => openReset(user)}>비밀번호 재설정</Button>
                                                <Button size="sm" onClick={() => toggleAdmin(user)}>{user.is_system_admin ? '관리자 해제' : '관리자 지정'}</Button>
                                                <Button size="sm" kind={user.is_active ? 'danger' : 'secondary'} onClick={() => setToggling(user)}>
                                                    {user.is_active ? '비활성화' : '활성화'}
                                                </Button>
                                            </div>
                                        </Td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                    {pagination}
                    </>
                )}
            </Card>
        </div>
    );
}
