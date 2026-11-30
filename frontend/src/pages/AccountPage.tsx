// 내 계정 화면: 프로필(표시 이름 변경·로그인 ID·권한), 비밀번호 변경, 내가 속한 프로젝트와 역할.
// 비밀번호를 바꾸면 다른 기기의 로그인은 끝난다. 로그인 ID와 권한은 시스템 관리자만 바꾼다.
import {type FormEvent, useEffect, useState} from 'react';
import {Link} from 'react-router';

import {explain, sendJson} from '../api';
import {useAuth} from '../auth';
import {ChevronRightIcon, ShieldIcon} from '../components/icons';
import {ProjectIcon} from '../components/ProjectIcon';
import {useToast} from '../components/toast';
import {Avatar, Button, Card, Notice, PageHeader, ROLE_LABELS, Tag, TextField} from '../components/ui';
import {useProjects} from '../projects';

// 표시 이름을 바꾸는 카드.
function ProfileCard() {
    const {user, updateProfile} = useAuth();
    const toast = useToast();
    const [name, setName] = useState(user?.display_name ?? '');
    const [error, setError] = useState('');
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        setName(user?.display_name ?? '');
    }, [user?.display_name]);

    // 새 이름을 저장한다.
    async function submit(event: FormEvent) {
        event.preventDefault();
        setSaving(true);
        setError('');
        try {
            await updateProfile(name.trim());
            toast('success', '표시 이름을 바꿨습니다.');
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setSaving(false);
        }
    }

    const changed = name.trim() !== '' && name.trim() !== user?.display_name;
    return (
        <Card title="프로필" description="표시 이름은 채팅·구성원 목록·사용량에 보입니다.">
            <div className="mb-5 flex items-center gap-4">
                {user && <Avatar name={user.display_name} size="lg" />}
                <div className="min-w-0">
                    <p className="truncate text-[15px] font-semibold text-slate-950">{user?.display_name}</p>
                    <p className="flex items-center gap-2 text-[13px] text-slate-500">
                        <span className="font-mono">{user?.login}</span>
                        {user?.is_system_admin && (
                            <Tag>
                                <ShieldIcon size={12} weight="fill" />
                                <span className="ml-1">시스템 관리자</span>
                            </Tag>
                        )}
                    </p>
                </div>
            </div>
            <form onSubmit={submit} className="space-y-3">
                <TextField label="표시 이름" value={name} maxLength={100} onChange={(event) => setName(event.target.value)} required />
                <TextField label="로그인 ID" value={user?.login ?? ''} disabled hint="로그인 ID는 바꿀 수 없습니다." />
                <Notice kind="error">{error}</Notice>
                <Button kind="primary" type="submit" disabled={!changed || saving}>{saving ? '저장 중…' : '이름 저장'}</Button>
            </form>
        </Card>
    );
}

// 현재·새 비밀번호를 받아 바꾸는 카드.
function PasswordCard() {
    const [current, setCurrent] = useState('');
    const [next, setNext] = useState('');
    const [confirm, setConfirm] = useState('');
    const [notice, setNotice] = useState<{kind: 'error' | 'success'; text: string} | null>(null);

    // 새 비밀번호 확인이 맞으면 변경을 요청한다.
    async function submit(event: FormEvent) {
        event.preventDefault();
        if (next !== confirm) {
            setNotice({kind: 'error', text: '새 비밀번호 확인이 다릅니다.'});
            return;
        }
        try {
            await sendJson('POST', '/api/auth/password', {current_password: current, new_password: next});
            setCurrent('');
            setNext('');
            setConfirm('');
            setNotice({kind: 'success', text: '비밀번호를 바꿨습니다. 다른 기기의 로그인은 끝났습니다.'});
        } catch (failure) {
            setNotice({kind: 'error', text: explain(failure)});
        }
    }

    const tooShort = next.length > 0 && next.length < 12;
    return (
        <Card title="비밀번호" description="바꾸면 이 기기를 제외한 다른 기기의 로그인이 끝납니다.">
            <form onSubmit={submit} className="space-y-3">
                <TextField label="현재 비밀번호" type="password" placeholder="지금 쓰는 비밀번호" autoComplete="current-password" value={current} onChange={(event) => setCurrent(event.target.value)} required />
                <TextField label="새 비밀번호" type="password" placeholder="12자 이상" autoComplete="new-password" hint={tooShort ? `${12 - next.length}자 더 필요합니다.` : '12자 이상 128자 이하'} value={next} onChange={(event) => setNext(event.target.value)} required />
                <TextField label="새 비밀번호 확인" type="password" placeholder="한 번 더 입력" autoComplete="new-password" value={confirm} onChange={(event) => setConfirm(event.target.value)} required />
                {notice && <Notice kind={notice.kind}>{notice.text}</Notice>}
                <Button kind="primary" type="submit" disabled={!current || next.length < 12 || !confirm}>비밀번호 변경</Button>
            </form>
        </Card>
    );
}

// 내가 볼 수 있는 프로젝트와 역할 목록.
function MyProjectsCard() {
    const {projects} = useProjects();
    const {user} = useAuth();

    return (
        <Card padded={false} className="self-start" title="내 프로젝트" description={user?.is_system_admin ? '시스템 관리자는 모든 프로젝트에서 관리자 권한을 가집니다.' : '프로젝트마다 역할이 다릅니다.'}>
            {projects?.length === 0 && <p className="px-5 py-6 text-[13px] text-slate-500">참여한 프로젝트가 없습니다.</p>}
            <ul className="max-h-[28rem] divide-y divide-slate-900/[.05] overflow-y-auto">
                {projects?.map((project) => (
                    <li key={project.id}>
                        <Link to={`/projects/${project.id}`} className="flex items-center gap-3 px-5 py-2.5 transition-colors hover:bg-slate-50">
                            <ProjectIcon icon={project.icon} color={project.color} size="sm" />
                            <span className="min-w-0 flex-1 truncate text-[13.5px] font-medium text-slate-900">{project.name}</span>
                            <Tag>{ROLE_LABELS[project.role]}</Tag>
                            <ChevronRightIcon size={13} className="text-slate-300" />
                        </Link>
                    </li>
                ))}
            </ul>
        </Card>
    );
}

// 내 계정 화면 전체.
export default function AccountPage() {
    useEffect(() => {
        document.title = '내 계정 · Folqena';
    }, []);

    return (
        <div className="space-y-6">
            <PageHeader title="내 계정" description="프로필과 비밀번호를 관리하고 참여한 프로젝트를 봅니다." />
            <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
                <div className="space-y-5">
                    <ProfileCard />
                    <PasswordCard />
                </div>
                <MyProjectsCard />
            </div>
        </div>
    );
}
