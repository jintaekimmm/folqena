// 답변 모델 화면(시스템 관리자): 시스템 기본 답변 모델·방식과, 프로젝트가 고를 수 있는 모델 목록.
// 등록할 때마다 Gateway에 등록하고 짧은 시험 호출이 성공해야 적용한다. 접속 키는 다시 보여 주지 않는다.
import {type FormEvent, type ReactNode, useCallback, useEffect, useState} from 'react';

import {explain, getJson, sendJson} from '../../api';
import {ChipIcon, PlusIcon, TrashIcon} from '../../components/icons';
import {ConfirmDialog, Modal} from '../../components/overlay';
import {useToast} from '../../components/toast';
import {Button, Card, EmptyState, MODE_LABELS, Notice, PageHeader, SelectField, Spinner, Tag, TextField, formatTime} from '../../components/ui';
import type {CatalogModel, ModelConfig, SystemModel} from '../../types';

// OpenAI API 공식 주소. "OpenAI API"를 고르면 이 주소와 외부 제공자로 채운다(주소는 바꿀 수 있다).
const OPENAI_URL = 'https://api.openai.com/v1';

// 화면에서 고르는 제공자. OpenAI API는 서버 쪽 종류로는 openai_compatible이다.
type Provider = ModelConfig['kind'] | 'openai';

// 현재 접속 설정이 어느 제공자 선택에 해당하는지 정한다.
function providerOf(config: ModelConfig): Provider {
    if (config.kind === 'openai_compatible' && (config.base_url ?? '').trim() === OPENAI_URL) {
        return 'openai';
    }
    return config.kind;
}

// 접속 설정 입력칸(종류·위치·주소·모델 이름·접속 키)을 보여 주고 바뀐 값을 알린다.
function ModelConfigFields({config, onChange, externalAllowed}: {
    config: ModelConfig;
    onChange: (next: ModelConfig) => void;
    externalAllowed: boolean;
}) {
    // 한 항목만 바꾼 새 설정을 알린다.
    function update(values: Partial<ModelConfig>) {
        onChange({...config, ...values});
    }

    // 제공자를 바꾼다. OpenAI API·Claude API는 외부 제공자라서 위치를 외부로 바꾸고, OpenAI API는 공식 주소를
    // 채운다. 다른 종류로 바꾸면 자동으로 채운 OpenAI 주소는 지운다.
    function changeProvider(provider: Provider) {
        const filledOpenAiUrl = (config.base_url ?? '').trim() === OPENAI_URL;
        if (provider === 'openai') {
            update({kind: 'openai_compatible', scope: 'external', base_url: OPENAI_URL});
        } else if (provider === 'anthropic') {
            update({kind: 'anthropic', scope: 'external', base_url: filledOpenAiUrl ? '' : config.base_url});
        } else if (provider === 'openai_compatible') {
            update({kind: provider, scope: 'internal', base_url: filledOpenAiUrl ? '' : config.base_url});
        } else {
            update({kind: provider, scope: 'internal'});
        }
    }

    const provider = providerOf(config);
    const anthropic = config.kind === 'anthropic';
    const hostedProvider = provider === 'openai' || anthropic;
    const modelPlaceholder = {ollama: '예: qwen3:8b', openai: 'OpenAI 모델 이름', openai_compatible: '서버의 모델 이름', anthropic: '예: claude-sonnet-5-5'}[provider];

    return (
        <div className="grid gap-3 sm:grid-cols-2">
            <SelectField label="종류" value={provider} onChange={(event) => changeProvider(event.target.value as Provider)}>
                <option value="ollama">Ollama</option>
                <option value="openai" disabled={!externalAllowed}>
                    OpenAI API{externalAllowed ? '' : ' (서버 정책상 금지)'}
                </option>
                <option value="openai_compatible">OpenAI 호환 서버(vLLM 등)</option>
                <option value="anthropic" disabled={!externalAllowed}>
                    Anthropic Claude API{externalAllowed ? '' : ' (서버 정책상 금지)'}
                </option>
            </SelectField>
            <SelectField label="위치" value={config.scope} onChange={(event) => update({scope: event.target.value as ModelConfig['scope']})}>
                <option value="internal" disabled={hostedProvider}>내부(조직 안 서버)</option>
                <option value="external" disabled={!externalAllowed}>
                    외부 제공자{externalAllowed ? '' : ' (서버 정책상 금지)'}
                </option>
            </SelectField>
            {config.kind === 'ollama' ? (
                <>
                    <TextField label="호스트" placeholder="예: 192.168.0.20 또는 ollama.internal" value={config.host ?? ''} onChange={(event) => update({host: event.target.value})} required />
                    <TextField label="포트" type="number" placeholder="11434" value={config.port ?? 11434} onChange={(event) => update({port: Number(event.target.value)})} required />
                </>
            ) : (
                <>
                    <div className="sm:col-span-2">
                        <TextField
                            label={anthropic ? '기본 주소(선택)' : '기본 주소'}
                            placeholder={anthropic ? '비우면 https://api.anthropic.com' : '예: https://llm.internal:8000/v1'}
                            value={config.base_url ?? ''}
                            onChange={(event) => update({base_url: event.target.value})}
                            required={!anthropic}
                        />
                    </div>
                    <div className="sm:col-span-2">
                        <TextField
                            label={hostedProvider ? 'API 키' : 'API 키(선택)'}
                            type="password"
                            placeholder="저장 뒤 다시 보이지 않음"
                            autoComplete="off"
                            value={config.api_key ?? ''}
                            onChange={(event) => update({api_key: event.target.value})}
                            required={hostedProvider}
                        />
                    </div>
                </>
            )}
            <TextField label="모델 이름" placeholder={modelPlaceholder} value={config.model} onChange={(event) => update({model: event.target.value})} required />
            {config.kind === 'ollama' && (
                <label className="flex cursor-pointer items-center gap-2 self-end pb-2 text-sm text-slate-700">
                    <input type="checkbox" className="h-4 w-4 cursor-pointer accent-slate-900" checked={config.tls ?? false} onChange={(event) => update({tls: event.target.checked})} />
                    HTTPS로 연결
                </label>
            )}
        </div>
    );
}

// 입력값에서 서버로 보낼 접속 설정만 고른다(빈 접속 키는 보내지 않는다).
function configBody(config: ModelConfig): ModelConfig {
    if (config.kind === 'ollama') {
        return {kind: config.kind, scope: config.scope, model: config.model.trim(), host: (config.host ?? '').trim(), port: config.port ?? 11434, tls: config.tls ?? false};
    }
    const body: ModelConfig = {kind: config.kind, scope: config.scope, model: config.model.trim()};
    const baseUrl = (config.base_url ?? '').trim();
    // Anthropic은 주소를 비우면 서버가 공식 주소를 쓴다.
    if (baseUrl || config.kind !== 'anthropic') {
        body.base_url = baseUrl;
    }
    if (config.api_key) {
        body.api_key = config.api_key;
    }
    return body;
}

const EMPTY_CONFIG: ModelConfig = {kind: 'ollama', scope: 'internal', model: '', host: '', port: 11434, tls: false};

// 정의 목록 한 줄(이름·값).
function Detail({label, children}: {label: string; children: ReactNode}) {
    return (
        <div className="flex gap-4 py-2 text-sm">
            <dt className="w-28 shrink-0 text-slate-500">{label}</dt>
            <dd className="min-w-0 text-slate-900">{children}</dd>
        </div>
    );
}

// 시스템 기본과 카탈로그를 보여 주고 바꾼다.
export default function ModelsPage() {
    const toast = useToast();
    const [system, setSystem] = useState<SystemModel | null>(null);
    const [catalog, setCatalog] = useState<CatalogModel[]>([]);
    const [dialog, setDialog] = useState<'system' | 'catalog' | null>(null);
    const [config, setConfig] = useState<ModelConfig>(EMPTY_CONFIG);
    const [catalogName, setCatalogName] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [dialogError, setDialogError] = useState('');
    const [removing, setRemoving] = useState<CatalogModel | null>(null);

    // 시스템 기본과 카탈로그를 다시 읽는다.
    const load = useCallback(async () => {
        try {
            setSystem(await getJson<SystemModel>('/api/admin/answer-model'));
            setCatalog(await getJson<CatalogModel[]>('/api/admin/models'));
        } catch (failure) {
            setError(explain(failure));
        }
    }, []);

    useEffect(() => {
        load();
    }, [load]);

    // 오래 걸리는 요청(등록·시험)을 보내고 결과를 알린다. 실패하면 오류 문구를 돌려준다.
    async function run(method: string, path: string, body: unknown, done: string): Promise<string | null> {
        setBusy(true);
        try {
            await sendJson(method, path, body);
            toast('success', done);
            return null;
        } catch (failure) {
            return explain(failure);
        } finally {
            setBusy(false);
            await load();
        }
    }

    // 모델 입력 대화상자를 빈 값으로 연다.
    function openDialog(kind: 'system' | 'catalog') {
        setConfig(EMPTY_CONFIG);
        setCatalogName('');
        setDialogError('');
        setDialog(kind);
    }

    // 대화상자 입력을 시스템 기본 변경 또는 카탈로그 추가로 보낸다.
    async function submit(event: FormEvent) {
        event.preventDefault();
        const failure = dialog === 'system'
            ? await run('PUT', '/api/admin/answer-model', configBody(config), '시스템 기본 모델을 바꿨습니다.')
            : await run('POST', '/api/admin/models', {display_name: catalogName.trim(), config: configBody(config)}, '모델을 추가했습니다. 각 프로젝트 설정에서 고를 수 있습니다.');
        setDialogError(failure ?? '');
        if (!failure) {
            setDialog(null);
        }
    }

    // 시스템 기본 답변 방식을 바꾼다.
    async function changeMode(value: string) {
        const failure = await run('PUT', '/api/admin/answer-mode', {mode: value || null}, '답변 방식을 바꿨습니다.');
        if (failure) {
            toast('error', failure);
        }
    }

    // 시스템 기본 모델을 서버 기본값으로 되돌린다.
    async function resetSystem() {
        const failure = await run('POST', '/api/admin/answer-model/reset', undefined, '서버 기본 모델로 되돌렸습니다.');
        if (failure) {
            toast('error', failure);
        }
    }

    // 확인 대화상자에서 고른 카탈로그 모델을 지운다.
    async function removeCatalog() {
        const entry = removing;
        setRemoving(null);
        if (entry) {
            const failure = await run('DELETE', `/api/admin/models/${entry.id}`, undefined, `'${entry.display_name}'을(를) 삭제했습니다.`);
            if (failure) {
                toast('error', failure);
            }
        }
    }

    const externalAllowed = system?.external_allowed ?? false;
    return (
        <div className="space-y-6">
            <PageHeader title="답변 모델" description="채팅·답변·연관어 제안에 쓰는 모델입니다. 모든 프로젝트가 기본으로 쓸 모델을 정하고, 프로젝트마다 다른 모델을 쓰게 하려면 아래 목록에 추가합니다." />
            <Notice kind="error">{error}</Notice>
            <Modal
                open={dialog !== null}
                size="lg"
                title={dialog === 'system' ? '시스템 기본 모델 바꾸기' : '프로젝트에서 쓸 모델 추가'}
                description="Gateway에 등록하고 짧은 확인 호출이 성공해야 적용합니다. 수십 초 걸릴 수 있습니다."
                onClose={() => setDialog(null)}
                footer={
                    <>
                        <Button onClick={() => setDialog(null)} disabled={busy}>취소</Button>
                        <Button kind="primary" type="submit" form="model-form" disabled={busy}>
                            {busy && <Spinner className="h-3.5 w-3.5" />}
                            {busy ? '연결 확인 중…' : '연결 확인 후 적용'}
                        </Button>
                    </>
                }
            >
                <form id="model-form" onSubmit={submit} className="space-y-4">
                    {dialog === 'catalog' && (
                        <TextField label="표시 이름" placeholder="예: GPU 서버 · qwen3 8B" hint="프로젝트 설정의 답변 모델 목록에 이 이름으로 보입니다." maxLength={100} value={catalogName} onChange={(event) => setCatalogName(event.target.value)} required />
                    )}
                    <ModelConfigFields config={config} onChange={setConfig} externalAllowed={externalAllowed} />
                    <Notice kind="error">{dialogError}</Notice>
                </form>
            </Modal>
            <ConfirmDialog
                open={removing !== null}
                title="모델을 삭제할까요?"
                description={`'${removing?.display_name ?? ''}'을(를) Gateway와 목록에서 삭제합니다. 이 모델을 고른 프로젝트는 시스템 기본 모델로 돌아갑니다.`}
                confirmLabel="삭제"
                danger
                onConfirm={removeCatalog}
                onClose={() => setRemoving(null)}
            />
            {system && (
                <Card
                    title="시스템 기본"
                    description="프로젝트가 따로 고르지 않으면 이 모델과 답변 방식을 씁니다."
                    actions={
                        <>
                            {system.source === 'custom' && <Button size="sm" disabled={busy} onClick={resetSystem}>{system.default_gateway_model ? '서버 기본값으로' : '선택 해제'}</Button>}
                            <Button size="sm" kind="primary" disabled={busy} onClick={() => openDialog('system')}>모델 바꾸기</Button>
                        </>
                    }
                >
                    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_18rem]">
                        <dl className="divide-y divide-slate-100">
                            <Detail label="모델">
                                {system.source === 'default' ? (
                                    system.default_gateway_model ? (
                                        <span>서버 기본값 <span className="font-mono text-xs text-slate-500">{system.default_gateway_model}</span></span>
                                    ) : (
                                        <span className="text-slate-500">아직 없음. "모델 바꾸기"로 등록하기 전까지 채팅은 관련 문서 문단만 보여 줍니다.</span>
                                    )
                                ) : (
                                    <span className="flex flex-wrap items-center gap-1.5">
                                        <span className="font-medium">{system.model}</span>
                                        <Tag tone={system.scope === 'external' ? 'violet' : 'slate'}>{system.scope === 'external' ? '외부 제공자' : '내부'}</Tag>
                                        <span className="font-mono text-xs break-all text-slate-500">{system.endpoint}</span>
                                    </span>
                                )}
                            </Detail>
                            <Detail label="외부 제공자">{externalAllowed ? '허용' : '서버 정책상 금지. 허용하려면 서버에서 FOLQENA_ALLOW_EXTERNAL_MODELS=true docker/setup LOCAL'}</Detail>
                        </dl>
                        <SelectField label="답변 방식" value={system.answer_mode_is_default ? '' : system.answer_mode} disabled={busy} onChange={(event) => changeMode(event.target.value)}>
                            <option value="">서버 기본값 ({MODE_LABELS[system.default_answer_mode]})</option>
                            <option value="rag">RAG</option>
                            <option value="agentic">Agentic RAG</option>
                        </SelectField>
                    </div>
                </Card>
            )}
            <Card
                padded={false}
                title="프로젝트에서 쓸 모델"
                description="여기 추가한 모델은 각 프로젝트의 설정 > 답변 설정 > 답변 모델에서 시스템 기본 대신 고를 수 있습니다. 프로젝트 관리자가 고르며, 고르지 않은 프로젝트는 시스템 기본 모델을 씁니다."
                actions={<Button size="sm" kind="primary" icon={<PlusIcon size={14} />} disabled={busy} onClick={() => openDialog('catalog')}>모델 추가</Button>}
            >
                {catalog.length === 0 ? (
                    <EmptyState icon={<ChipIcon size={22} />} title="추가한 모델이 없습니다">모든 프로젝트가 시스템 기본 모델을 씁니다.</EmptyState>
                ) : (
                    <ul className="divide-y divide-slate-100">
                        {catalog.map((entry) => (
                            <li key={entry.id} className="flex flex-wrap items-center gap-4 px-5 py-4">
                                <span className="flex h-10 w-10 items-center justify-center rounded-lg bg-slate-100 text-slate-500"><ChipIcon size={18} /></span>
                                <div className="min-w-0 flex-1">
                                    <p className="flex flex-wrap items-center gap-2 font-medium text-slate-900">
                                        {entry.display_name}
                                        <Tag tone={entry.scope === 'external' ? 'violet' : 'slate'}>{entry.scope === 'external' ? '외부 제공자' : '내부'}</Tag>
                                        {entry.has_api_key && <Tag>API 키 있음</Tag>}
                                    </p>
                                    <p className="mt-0.5 truncate font-mono text-xs text-slate-500">{entry.kind} · {entry.endpoint} · {entry.model}</p>
                                </div>
                                <span className="text-xs text-slate-400">{formatTime(entry.created_at)}</span>
                                <Button size="sm" kind="danger" icon={<TrashIcon size={14} />} disabled={busy} onClick={() => setRemoving(entry)}>삭제</Button>
                            </li>
                        ))}
                    </ul>
                )}
            </Card>
        </div>
    );
}
