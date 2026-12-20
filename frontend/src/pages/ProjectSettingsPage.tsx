// 프로젝트 설정 화면: 일반(이름·설명·아이콘·색), 채팅·연관어 제안에 쓸 답변 모델(시스템 관리자가 등록한
// 목록에서)과 답변 방식·검색어 확장, 에이전트, 동의어 사전. 관리자만 바꿀 수 있고, 모델·방식을 고르지 않으면 시스템 기본을 쓴다.
import {type FormEvent, type ReactNode, useEffect, useState} from 'react';
import {useNavigate} from 'react-router';

import {explain, getJson, sendJson} from '../api';
import {useAuth} from '../auth';
import ProjectDetailsFields, {type ProjectDetails, detailsEqual, detailsValid} from '../components/ProjectDetailsFields';
import AgentsCard from '../components/AgentsCard';
import ApiKeysCard from '../components/ApiKeysCard';
import SynonymEditor from '../components/SynonymEditor';
import {useToast} from '../components/toast';
import {Button, Card, Loading, MODE_LABELS, Notice, SettingRow, Tag, inputClass} from '../components/ui';
import {useProjects} from '../projects';
import type {AnswerMode, Project, ProjectSettings} from '../types';
import {projectApi, useProject} from './ProjectLayout';

// 프로젝트에서 입력칸 값을 만든다.
function detailsOf(project: Project): ProjectDetails {
    return {name: project.name, description: project.description, icon: project.icon, color: project.color};
}

// 일반 설정 카드: 이름·설명·아이콘·색. 저장하면 사이드바·목록도 공용 목록을 다시 읽어 바로 바뀐다.
// 보관·보관 해제(프로젝트 관리자)와 삭제(시스템 관리자). 삭제는 프로젝트 이름을 다시 입력해야 한다.
function LifecycleCard({project}: {project: Project}) {
    const toast = useToast();
    const navigate = useNavigate();
    const {user} = useAuth();
    const {reload} = useProjects();
    const [confirmName, setConfirmName] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const archived = project.archived_at !== null;

    if (project.role !== 'admin') {
        return null;
    }

    // 보관 상태를 바꾸고 목록을 다시 읽는다.
    async function toggleArchive() {
        setBusy(true);
        setError('');
        try {
            await sendJson<Project>('POST', `${projectApi(project)}/${archived ? 'unarchive' : 'archive'}`);
            await reload();
            toast('success', archived ? '보관을 해제했습니다.' : '프로젝트를 보관했습니다.');
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setBusy(false);
        }
    }

    // 이름을 확인해 프로젝트를 삭제하고 목록으로 돌아간다.
    async function remove(event: FormEvent) {
        event.preventDefault();
        setBusy(true);
        setError('');
        try {
            await sendJson<void>('DELETE', projectApi(project), {confirm_name: confirmName});
            await reload();
            toast('success', '프로젝트를 삭제했습니다.');
            navigate('/', {replace: true});
        } catch (failure) {
            setError(explain(failure));
            setBusy(false);
        }
    }

    return (
        <Card title="보관·삭제" description="보관하면 문서와 대화를 볼 수만 있습니다. 삭제는 되돌릴 수 없습니다.">
            <div className="space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                    <p className="text-sm text-slate-600">
                        {archived ? '보관한 프로젝트입니다. 해제하면 다시 업로드하고 질문할 수 있습니다.' : '업로드·질문·설정 변경을 막고 목록의 "보관됨"으로 옮깁니다.'}
                    </p>
                    <Button onClick={toggleArchive} disabled={busy}>{archived ? '보관 해제' : '보관하기'}</Button>
                </div>
                {user?.is_system_admin && (
                    <form onSubmit={remove} className="space-y-2 rounded-lg border border-rose-200 bg-rose-50/50 p-3.5">
                        <p className="text-sm text-rose-800">
                            삭제하면 바로 아무도 볼 수 없고, 원본·분석 결과 파일과 검색 데이터는 잠시 뒤 지워집니다. 사용량 기록만 남습니다.
                            확인을 위해 프로젝트 이름 <strong>{project.name}</strong>을 입력하세요.
                        </p>
                        <div className="flex flex-wrap gap-2">
                            <input
                                aria-label="삭제 확인용 프로젝트 이름"
                                value={confirmName}
                                maxLength={100}
                                onChange={(event) => setConfirmName(event.target.value)}
                                className={`${inputClass} max-w-xs`}
                            />
                            <Button kind="danger" type="submit" disabled={busy || confirmName !== project.name}>프로젝트 삭제</Button>
                        </div>
                    </form>
                )}
                <Notice kind="error">{error}</Notice>
            </div>
        </Card>
    );
}

// 프로젝트 이름·설명·아이콘·색을 고치는 카드. 관리자가 아니거나 보관한 프로젝트면 읽기 전용이다.
function GeneralCard({project}: {project: Project}) {
    const toast = useToast();
    const {reload} = useProjects();
    const locked = project.role !== 'admin' || project.archived_at !== null;
    const [details, setDetails] = useState<ProjectDetails>(() => detailsOf(project));
    const [error, setError] = useState('');
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        setDetails(detailsOf(project));
    }, [project]);

    // 바뀐 값을 저장한다.
    async function save(event: FormEvent) {
        event.preventDefault();
        setSaving(true);
        setError('');
        try {
            await sendJson<Project>('PATCH', projectApi(project), {
                name: details.name.trim(),
                description: details.description.trim(),
                icon: details.icon,
                color: details.color,
            });
            await reload();
            toast('success', '프로젝트 정보를 저장했습니다.');
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setSaving(false);
        }
    }

    const changed = !detailsEqual(details, detailsOf(project));
    return (
        <Card
            title="일반"
            description="목록·사이드바·전환기에 보이는 이름과 표시입니다."
            actions={
                !locked && (
                    <>
                        {changed && (
                            <Button onClick={() => setDetails(detailsOf(project))} disabled={saving}>
                                되돌리기
                            </Button>
                        )}
                        <Button kind="primary" type="submit" form="project-general-form" disabled={!changed || saving || !detailsValid(details)}>
                            {saving ? '저장 중…' : '변경 저장'}
                        </Button>
                    </>
                )
            }
        >
            <form id="project-general-form" onSubmit={save} className="space-y-4">
                <ProjectDetailsFields value={details} onChange={setDetails} disabled={locked || saving} />
                <Notice kind="error">{error}</Notice>
            </form>
        </Card>
    );
}

// 고를 수 있는 값 하나(라디오 카드).
function Choice({name, checked, disabled, onChange, title, description, tag}: {
    name: string;
    checked: boolean;
    disabled: boolean;
    onChange: () => void;
    title: string;
    description?: string;
    tag?: ReactNode;
}) {
    return (
        <label className={`flex items-start gap-3 rounded-lg border p-3.5 text-sm transition ${disabled ? 'cursor-not-allowed opacity-70' : 'cursor-pointer'} ${checked ? 'border-slate-800 bg-slate-50' : 'border-slate-200 bg-white hover:bg-slate-50'}`}>
            <input type="radio" name={name} className="mt-0.5 cursor-pointer accent-slate-900" checked={checked} disabled={disabled} onChange={onChange} />
            <span className="min-w-0 flex-1">
                <span className="flex flex-wrap items-center gap-2 font-medium text-slate-900">{title}{tag}</span>
                {description && <span className="mt-0.5 block text-slate-500">{description}</span>}
            </span>
        </label>
    );
}

// 켜고 끄는 값 하나(체크 카드).
function Toggle({checked, disabled, onChange, title, description}: {
    checked: boolean;
    disabled: boolean;
    onChange: (checked: boolean) => void;
    title: string;
    description: string;
}) {
    return (
        <label className={`flex items-start gap-3 rounded-lg border p-3.5 text-sm transition ${disabled ? 'cursor-not-allowed opacity-70' : 'cursor-pointer'} ${checked ? 'border-slate-800 bg-slate-50' : 'border-slate-200 bg-white hover:bg-slate-50'}`}>
            <input type="checkbox" className="mt-0.5 h-4 w-4 cursor-pointer accent-slate-900" checked={checked} disabled={disabled} onChange={(event) => onChange(event.target.checked)} />
            <span>
                <span className="block font-medium text-slate-900">{title}</span>
                <span className="mt-0.5 block text-slate-500">{description}</span>
            </span>
        </label>
    );
}

// 현재 설정을 보여 주고 관리자는 바꿀 수 있게 한다.
export default function ProjectSettingsPage() {
    const project = useProject();
    const toast = useToast();
    const path = `${projectApi(project)}/settings`;
    const [settings, setSettings] = useState<ProjectSettings | null>(null);
    const [modelId, setModelId] = useState('');
    const [mode, setMode] = useState('');
    const [expansion, setExpansion] = useState(false);
    const [pageImages, setPageImages] = useState(false);
    const [error, setError] = useState('');
    const [saving, setSaving] = useState(false);

    // 받은 설정을 화면과 입력값에 반영한다.
    function apply(loaded: ProjectSettings) {
        setSettings(loaded);
        setModelId(loaded.model_id ?? '');
        setMode(loaded.answer_mode ?? '');
        setExpansion(loaded.query_expansion);
        setPageImages(loaded.page_images);
    }

    useEffect(() => {
        // 현재 설정을 읽는다.
        async function load() {
            try {
                apply(await getJson<ProjectSettings>(path));
            } catch (failure) {
                setError(explain(failure));
            }
        }

        load();
    }, [path]);

    // 고른 값을 저장한다. 빈 값은 시스템 기본이다.
    async function save() {
        setSaving(true);
        try {
            const body = {model_id: modelId || null, answer_mode: (mode || null) as AnswerMode | null, query_expansion: expansion, page_images: pageImages};
            apply(await sendJson<ProjectSettings>('PUT', path, body));
            setError('');
            toast('success', '설정을 저장했습니다.');
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setSaving(false);
        }
    }

    if (!settings) {
        return error ? <Notice kind="error">{error}</Notice> : <Loading>설정을 불러오는 중입니다.</Loading>;
    }

    const locked = !settings.can_edit || project.archived_at !== null;
    const changed = (settings.model_id ?? '') !== modelId || (settings.answer_mode ?? '') !== mode || settings.query_expansion !== expansion || settings.page_images !== pageImages;
    return (
        <div className="max-w-4xl space-y-4">
            <Notice kind="error">{error}</Notice>
            {locked && project.archived_at === null && <Notice>프로젝트 관리자만 바꿀 수 있습니다. 지금 설정을 보여 줍니다.</Notice>}
            <GeneralCard project={project} />
            <Card
                title="답변 설정"
                description={settings.effective_model ? `지금 ${settings.effective_model} · ${MODE_LABELS[settings.effective_answer_mode]}(으)로 답합니다.` : '답변 모델이 아직 없어 채팅은 관련 문서 문단만 보여 줍니다. 시스템 관리자가 "답변 모델" 화면에서 등록하면 답합니다.'}
                actions={!locked && <Button kind="primary" onClick={save} disabled={!changed || saving}>{saving ? '저장 중…' : '변경 저장'}</Button>}
            >
                <SettingRow title="답변 모델" description="채팅과 연관어 제안에 쓸 모델입니다. 고르지 않으면 시스템 기본 모델을 씁니다. 다른 모델이 목록에 없으면 시스템 관리자에게 '답변 모델' 화면의 '프로젝트에서 쓸 모델'에 추가를 요청하세요.">
                    <Choice name="model" checked={modelId === ''} disabled={locked} onChange={() => setModelId('')} title="시스템 기본" description={settings.system_model ?? '아직 없음(관련 문단만 보여 줌)'} />
                    {settings.options.map((option) => (
                        <Choice
                            key={option.id}
                            name="model"
                            checked={modelId === option.id}
                            disabled={locked}
                            onChange={() => setModelId(option.id)}
                            title={option.display_name}
                            tag={option.scope === 'external' ? <Tag tone="amber">외부</Tag> : <Tag>내부</Tag>}
                        />
                    ))}
                </SettingRow>
                <SettingRow
                    title="답변 방식"
                    description="Agentic RAG는 수 초~수십 초 더 걸립니다. 공개 문서 평가에서 큰 외부 모델은 정답이 늘었지만, 로컬 8B·20B 모델은 RAG보다 낫지 않았습니다."
                >
                    <Choice name="mode" checked={mode === ''} disabled={locked} onChange={() => setMode('')} title="시스템 기본" description={MODE_LABELS[settings.system_answer_mode]} />
                    <Choice name="mode" checked={mode === 'rag'} disabled={locked} onChange={() => setMode('rag')} title="RAG" description="질문으로 한 번 검색해 찾은 문서로 답합니다. 빠릅니다." />
                    <Choice name="mode" checked={mode === 'agentic'} disabled={locked} onChange={() => setMode('agentic')} title="Agentic RAG" description="모델이 검색어를 바꿔 여러 번 찾고 근거를 골라 답합니다." />
                </SettingRow>
                <SettingRow
                    title="검색어 확장"
                    description="질문을 검색하기 전에 답변 모델이 같은 뜻의 말·공식 용어를 몇 개 만들어 함께 찾습니다. 질문마다 모델 호출이 한 번 늘어 1~5초 더 걸립니다."
                >
                    <Toggle
                        checked={expansion}
                        disabled={locked}
                        onChange={setExpansion}
                        title="검색어 확장 사용"
                        description="동의어 사전에 없는 표현도 넓혀 찾습니다. 채팅에서 어떤 말을 덧붙였는지 보여 줍니다."
                    />
                </SettingRow>
                <SettingRow
                    title="원본 페이지 이미지"
                    description="답변 모델에 찾은 문단의 글자와 함께 그 문단이 있는 페이지의 이미지를 최대 3장 보냅니다(PDF·PNG·JPEG 문서). 표·도표 질문에 도움이 될 수 있지만 답변이 2배쯤 오래 걸립니다."
                >
                    <Toggle
                        checked={pageImages}
                        disabled={locked}
                        onChange={setPageImages}
                        title="원본 페이지 이미지 함께 보내기"
                        description="이미지를 읽는 모델에서만 켤 수 있으며, 저장할 때 확인합니다. 외부 모델을 쓰면 페이지 이미지도 그 제공자에게 보냅니다."
                    />
                </SettingRow>
            </Card>
            <AgentsCard base={projectApi(project)} models={settings.options} canEdit={!locked} />
            <SynonymEditor projectId={project.id} canEdit={!locked} />
            <ApiKeysCard project={project} />
            <LifecycleCard project={project} />
        </div>
    );
}
