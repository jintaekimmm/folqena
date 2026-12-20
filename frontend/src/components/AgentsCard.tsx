// 프로젝트 설정의 에이전트 카드: 채팅에서 골라 쓸 도우미의 지시문·모델·도구·문서 범위·호출 한도를 정한다.
// 구성원은 설정을 볼 수만 있고, 프로젝트 관리자가 만들고 바꾸고 지운다.
import {type FormEvent, useEffect, useState} from 'react';

import {explain, getJson, sendJson} from '../api';
import type {Agent, AgentTool, ModelOption, ScopeDocument} from '../types';
import {ConfirmDialog, Modal} from './overlay';
import {FileChoices, TagChoices} from './ScopePicker';
import {useToast} from './toast';
import {Button, Card, Loading, Notice, SelectField, TextField, inputClass} from './ui';

// 서버가 받는 상한과 같다.
const MAX_INSTRUCTIONS = 2000;
const MAX_AGENTS = 20;
const CALL_LIMITS = [2, 3, 4, 5, 6];

const TOOL_LABELS: Record<AgentTool, {title: string; description: string}> = {
    search_documents: {title: '다시 검색', description: '첫 검색에 답이 없으면 검색어를 바꿔 다시 찾습니다.'},
    read_neighbors: {title: '앞뒤 문단 읽기', description: '찾은 문단의 앞뒤가 잘렸으면 이어서 읽습니다.'},
};

// 입력 중인 에이전트 설정. id가 없으면 새로 만든다.
interface Draft {
    id: string | null;
    name: string;
    description: string;
    instructions: string;
    modelId: string;
    tools: AgentTool[];
    maxModelCalls: number;
    documents: ScopeDocument[];
    tags: string[];
}

const EMPTY_DRAFT: Draft = {
    id: null, name: '', description: '', instructions: '', modelId: '', tools: ['search_documents', 'read_neighbors'], maxModelCalls: 6, documents: [], tags: [],
};

// 저장된 에이전트를 입력값으로 바꾼다. 이름을 알 수 없는 파일도 남겨, 저장할 때 범위가 저절로 넓어지지 않게 한다.
function draftOf(agent: Agent): Draft {
    return {
        id: agent.id,
        name: agent.name,
        description: agent.description,
        instructions: agent.instructions,
        modelId: agent.model_id ?? '',
        tools: agent.tools,
        maxModelCalls: agent.max_model_calls,
        documents: agent.documents.map((document) => ({id: document.id, filename: document.filename ?? '(지웠거나 분석 중인 파일)'})),
        tags: agent.tags,
    };
}

// 에이전트가 찾는 문서 범위를 한 줄로 쓴다.
function scopeText(agent: Agent): string {
    const parts = [];
    if (agent.documents.length > 0) {
        parts.push(`파일 ${agent.documents.length}개`);
    }
    if (agent.tags.length > 0) {
        parts.push(agent.tags.map((tag) => `#${tag}`).join(' '));
    }
    return parts.length > 0 ? parts.join(' · ') : '프로젝트 전체';
}

// 에이전트 하나를 만들거나 바꾸는 대화상자.
function AgentDialog({base, start, models, onSaved, onClose}: {
    base: string;
    start: Draft;
    models: ModelOption[];
    onSaved: (agents: Agent[]) => void;
    onClose: () => void;
}) {
    const [draft, setDraft] = useState(start);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    // 목록에 있으면 빼고 없으면 더한다.
    function toggle<T>(items: T[], item: T, same: (other: T) => boolean): T[] {
        const rest = items.filter((other) => !same(other));
        return rest.length < items.length ? rest : [...items, item];
    }

    // 설정을 저장한다. 실패하면 적은 내용을 남겨 두고 이유를 보인다.
    async function save(event: FormEvent) {
        event.preventDefault();
        setBusy(true);
        setError('');
        const body = {
            name: draft.name,
            description: draft.description.trim(),
            instructions: draft.instructions,
            model_id: draft.modelId || null,
            tools: draft.tools,
            max_model_calls: draft.maxModelCalls,
            document_ids: draft.documents.map((document) => document.id),
            tags: draft.tags,
        };
        try {
            const path = draft.id ? `${base}/agents/${draft.id}` : `${base}/agents`;
            onSaved((await sendJson<{items: Agent[]}>(draft.id ? 'PUT' : 'POST', path, body)).items);
        } catch (failure) {
            setError(explain(failure));
            setBusy(false);
        }
    }

    const complete = draft.name.trim() !== '' && draft.instructions.trim() !== '';
    return (
        <Modal
            open
            size="lg"
            title={draft.id ? '에이전트 수정' : '에이전트 추가'}
            description="채팅에서 고르면 이 설정으로 답합니다. 문서 근거와 출처 확인은 일반 답변과 같습니다."
            onClose={onClose}
            footer={
                <>
                    <Button onClick={onClose}>닫기</Button>
                    <Button kind="primary" type="submit" form="agent-form" disabled={busy || !complete}>저장</Button>
                </>
            }
        >
            <form id="agent-form" onSubmit={save} className="max-h-[60vh] space-y-4 overflow-y-auto p-0.5">
                <Notice kind="error">{error}</Notice>
                <TextField label="이름" required maxLength={50} value={draft.name} onChange={(event) => setDraft({...draft, name: event.target.value})} />
                <TextField label="설명(선택)" maxLength={200} value={draft.description} onChange={(event) => setDraft({...draft, description: event.target.value})} />
                <label className="block text-sm">
                    <span className="mb-1.5 block text-[13px] font-medium text-slate-700">지시문</span>
                    <textarea
                        rows={5}
                        required
                        maxLength={MAX_INSTRUCTIONS}
                        value={draft.instructions}
                        onChange={(event) => setDraft({...draft, instructions: event.target.value})}
                        placeholder="예: 규정 이름과 조항을 먼저 적고, 기한과 금액은 목록으로 정리한다."
                        className={inputClass}
                    />
                    <span className="mt-1 block text-[12.5px] text-slate-500">역할·말투·답의 형식을 적습니다. 프로젝트 구성원이 볼 수 있습니다.</span>
                </label>
                <div className="grid gap-3 sm:grid-cols-2">
                    <SelectField label="답변 모델" value={draft.modelId} onChange={(event) => setDraft({...draft, modelId: event.target.value})}>
                        <option value="">프로젝트의 답변 모델</option>
                        {models.map((model) => <option key={model.id} value={model.id}>{model.display_name}{model.scope === 'external' ? ' (외부)' : ''}</option>)}
                    </SelectField>
                    <SelectField label="조사할 때 모델 호출 한도" disabled={draft.tools.length === 0} value={draft.maxModelCalls} onChange={(event) => setDraft({...draft, maxModelCalls: Number(event.target.value)})}>
                        {CALL_LIMITS.map((limit) => <option key={limit} value={limit}>{limit}번</option>)}
                    </SelectField>
                </div>
                <fieldset>
                    <legend className="mb-1.5 text-[13px] font-medium text-slate-700">쓸 수 있는 도구</legend>
                    <div className="space-y-1.5">
                        {(Object.keys(TOOL_LABELS) as AgentTool[]).map((tool) => (
                            <label key={tool} className="flex cursor-pointer items-start gap-2.5 text-[13.5px]">
                                <input
                                    type="checkbox"
                                    className="mt-0.5 h-4 w-4 shrink-0 cursor-pointer accent-slate-900"
                                    checked={draft.tools.includes(tool)}
                                    onChange={() => setDraft({...draft, tools: toggle(draft.tools, tool, (other) => other === tool)})}
                                />
                                <span>
                                    <span className="font-medium text-slate-800">{TOOL_LABELS[tool].title}</span>
                                    <span className="ml-1.5 text-slate-500">{TOOL_LABELS[tool].description}</span>
                                </span>
                            </label>
                        ))}
                    </div>
                    {draft.tools.length === 0 && <p className="mt-1.5 text-[12.5px] text-slate-500">도구가 없으면 질문으로 한 번 찾은 문서로 바로 답합니다.</p>}
                </fieldset>
                <p className="text-[13px] text-slate-500">아래에서 파일이나 태그를 고르면 그 문서에서만 찾습니다. 둘 다 고르면 모두 맞는 문서만 찾고, 고르지 않으면 프로젝트 전체에서 찾습니다.</p>
                <FileChoices base={base} chosen={draft.documents} onToggle={(document) => setDraft((previous) => ({...previous, documents: toggle(previous.documents, document, (other) => other.id === document.id)}))} />
                <TagChoices base={base} chosen={draft.tags} onToggle={(tag) => setDraft((previous) => ({...previous, tags: toggle(previous.tags, tag, (other) => other === tag)}))} />
            </form>
        </Modal>
    );
}

// base는 프로젝트 API의 기준 경로, models는 고를 수 있는 답변 모델이다.
export default function AgentsCard({base, models, canEdit}: {base: string; models: ModelOption[]; canEdit: boolean}) {
    const toast = useToast();
    const [agents, setAgents] = useState<Agent[] | null>(null);
    const [editing, setEditing] = useState<Draft | null>(null);
    const [removing, setRemoving] = useState<Agent | null>(null);
    const [error, setError] = useState('');

    useEffect(() => {
        getJson<{items: Agent[]}>(`${base}/agents`)
            .then((page) => setAgents(page.items))
            .catch((failure) => setError(explain(failure)));
    }, [base]);

    // 저장한 목록을 반영하고 대화상자를 닫는다.
    function applySaved(saved: Agent[]) {
        setAgents(saved);
        setEditing(null);
        toast('success', '에이전트를 저장했습니다.');
    }

    // 확인한 에이전트를 지운다.
    async function remove() {
        const target = removing;
        if (!target) {
            return;
        }
        setRemoving(null);
        try {
            await sendJson('DELETE', `${base}/agents/${target.id}`);
            setAgents((previous) => (previous ?? []).filter((agent) => agent.id !== target.id));
            toast('success', '에이전트를 지웠습니다.');
        } catch (failure) {
            toast('error', explain(failure));
        }
    }

    // 모델 이름을 찾는다. 고르지 않았으면 프로젝트의 모델을 쓴다.
    function modelName(agent: Agent): string {
        return models.find((model) => model.id === agent.model_id)?.display_name ?? '프로젝트의 답변 모델';
    }

    return (
        <Card
            title="에이전트"
            description="자주 하는 일에 맞춘 도우미입니다. 채팅에서 고르면 정한 지시문과 문서 범위로 답합니다."
            actions={canEdit && <Button onClick={() => setEditing(EMPTY_DRAFT)} disabled={agents === null || agents.length >= MAX_AGENTS}>에이전트 추가</Button>}
        >
            <Notice kind="error">{error}</Notice>
            {agents === null && !error && <Loading>에이전트를 불러오는 중입니다.</Loading>}
            {agents?.length === 0 && <p className="text-[13.5px] text-slate-500">아직 에이전트가 없습니다.</p>}
            <ul className="divide-y divide-slate-100">
                {agents?.map((agent) => (
                    <li key={agent.id} className="flex items-start gap-3 py-3 first:pt-0 last:pb-0">
                        <div className="min-w-0 flex-1 text-[13.5px]">
                            <p className="font-medium text-slate-900">{agent.name}</p>
                            {agent.description && <p className="mt-0.5 text-slate-600">{agent.description}</p>}
                            <p className="mt-1 line-clamp-3 whitespace-pre-wrap text-slate-500">{agent.instructions}</p>
                            <p className="mt-1 text-[12.5px] text-slate-500">{modelName(agent)} · {scopeText(agent)}</p>
                        </div>
                        {canEdit && (
                            <div className="flex shrink-0 gap-1.5">
                                <Button size="sm" onClick={() => setEditing(draftOf(agent))} aria-label={`${agent.name} 수정`}>수정</Button>
                                <Button size="sm" onClick={() => setRemoving(agent)} aria-label={`${agent.name} 삭제`}>삭제</Button>
                            </div>
                        )}
                    </li>
                ))}
            </ul>
            {editing && <AgentDialog base={base} start={editing} models={models} onSaved={applySaved} onClose={() => setEditing(null)} />}
            <ConfirmDialog
                open={removing !== null}
                title="에이전트를 지울까요?"
                description={`'${removing?.name ?? ''}'을(를) 채팅에서 고를 수 없게 됩니다. 이미 받은 답변은 남습니다.`}
                confirmLabel="삭제"
                danger
                onConfirm={remove}
                onClose={() => setRemoving(null)}
            />
        </Card>
    );
}
