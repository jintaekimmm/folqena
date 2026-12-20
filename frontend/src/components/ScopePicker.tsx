// 채팅에서 답을 찾을 문서를 좁히는 부품: 고른 조건을 보여 주는 줄과 파일·태그·올린 날짜를 고르는 대화상자.
// 조건을 여러 개 고르면 모두 만족하는 파일에서만 찾는다(태그끼리는 하나라도 붙어 있으면 된다).
import {useEffect, useState} from 'react';

import {explain, getJson} from '../api';
import type {DocumentPage, DocumentTag, MessageScope, ScopeDocument} from '../types';
import {CheckIcon, CloseIcon, FileIcon, SearchIcon, TagIcon} from './icons';
import {Modal} from './overlay';
import {Button, Notice, TextField, inputClass, useDebounced} from './ui';

// 서버가 받는 상한과 같다.
const MAX_DOCUMENTS = 50;
const MAX_TAGS = 10;
const LISTED_FILES = 20;

// 화면에서 고른 범위. 날짜는 사용자 시간대의 YYYY-MM-DD이고, 고르지 않으면 빈 글자다.
export interface ChosenScope {
    documents: ScopeDocument[];
    tags: string[];
    fromDate: string;
    toDate: string;
}

export const WHOLE_PROJECT: ChosenScope = {documents: [], tags: [], fromDate: '', toDate: ''};

// 고른 조건이 하나도 없는지 확인한다.
export function isWholeProject(scope: ChosenScope): boolean {
    return scope.documents.length === 0 && scope.tags.length === 0 && !scope.fromDate && !scope.toDate;
}

// 날짜(YYYY-MM-DD)에서 days일 뒤의 0시를 사용자 시간대로 구한다.
function startOfDay(date: string, days = 0): Date {
    const [year, month, day] = date.split('-').map(Number);
    return new Date(year, month - 1, day + days);
}

// 시각을 사용자 시간대의 YYYY-MM-DD로 바꾼다.
function dateText(value: Date): string {
    const month = String(value.getMonth() + 1).padStart(2, '0');
    const day = String(value.getDate()).padStart(2, '0');
    return `${value.getFullYear()}-${month}-${day}`;
}

// 고른 범위를 API 본문으로 바꾼다. 끝 날짜는 그날까지 포함하도록 다음 날 0시 전으로 보낸다.
export function scopeRequest(scope: ChosenScope): object | null {
    if (isWholeProject(scope)) {
        return null;
    }
    return {
        document_ids: scope.documents.map((document) => document.id),
        tags: scope.tags,
        uploaded_from: scope.fromDate ? startOfDay(scope.fromDate).toISOString() : null,
        uploaded_before: scope.toDate ? startOfDay(scope.toDate, 1).toISOString() : null,
    };
}

// 저장된 메시지의 범위를 화면에서 고른 범위로 되돌린다(같은 질문 다시 묻기와 표시에 쓴다).
export function scopeOfMessage(scope: MessageScope | null): ChosenScope {
    if (!scope) {
        return WHOLE_PROJECT;
    }
    return {
        documents: scope.documents,
        tags: scope.tags,
        fromDate: scope.uploaded_from ? dateText(new Date(scope.uploaded_from)) : '',
        toDate: scope.uploaded_before ? dateText(new Date(new Date(scope.uploaded_before).getTime() - 1)) : '',
    };
}

// 올린 날짜 조건을 글로 쓴다.
function periodLabel(scope: ChosenScope): string {
    return `올린 날짜 ${scope.fromDate || '처음'} ~ ${scope.toDate || '지금'}`;
}

// 범위를 한 줄로 쓴다. 파일이 여러 개면 첫 이름과 나머지 수만 쓴다.
export function scopeLabel(scope: ChosenScope): string {
    const parts: string[] = [];
    if (scope.documents.length > 0) {
        const others = scope.documents.length - 1;
        parts.push(others > 0 ? `${scope.documents[0].filename} 외 ${others}개` : scope.documents[0].filename);
    }
    if (scope.tags.length > 0) {
        parts.push(scope.tags.map((tag) => `#${tag}`).join(' '));
    }
    if (scope.fromDate || scope.toDate) {
        parts.push(periodLabel(scope));
    }
    return parts.join(' · ');
}

// 고른 파일을 이름으로 찾아 켜고 끄는 목록.
export function FileChoices({base, chosen, onToggle}: {base: string; chosen: ScopeDocument[]; onToggle: (document: ScopeDocument) => void}) {
    const [query, setQuery] = useState('');
    const [files, setFiles] = useState<ScopeDocument[] | null>(null);
    const [error, setError] = useState('');
    const searchText = useDebounced(query.trim());

    useEffect(() => {
        let current = true;

        // 검색할 수 있는(분석을 마친) 파일만 이름으로 찾는다. 늦게 온 이전 검색 결과는 버린다.
        async function load() {
            const params = new URLSearchParams({state: 'done', limit: String(LISTED_FILES)});
            if (searchText) {
                params.set('q', searchText);
            }
            try {
                const page = await getJson<DocumentPage>(`${base}/documents?${params}`);
                if (current) {
                    setFiles(page.items.map((item) => ({id: item.id, filename: item.filename})));
                    setError('');
                }
            } catch (failure) {
                if (current) {
                    setError(explain(failure));
                }
            }
        }

        load();
        return () => {
            current = false;
        };
    }, [base, searchText]);

    // 고른 파일을 항상 위에 두어 검색어를 바꿔도 풀 수 있게 한다.
    const chosenIds = new Set(chosen.map((document) => document.id));
    const listed = [...chosen, ...(files ?? []).filter((file) => !chosenIds.has(file.id))];

    return (
        <fieldset>
            <legend className="mb-1.5 text-[13px] font-medium text-slate-700">파일 {chosen.length > 0 && `(${chosen.length}개 고름)`}</legend>
            <label className="relative block">
                <span className="sr-only">범위에 넣을 파일 찾기</span>
                <SearchIcon size={15} className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-slate-400" />
                <input type="search" value={query} maxLength={100} onChange={(event) => setQuery(event.target.value)} placeholder="파일 이름" className={`${inputClass} pl-8`} />
            </label>
            {error && <div className="mt-2"><Notice kind="error">{error}</Notice></div>}
            <ul className="mt-2 max-h-48 overflow-y-auto rounded-md border border-slate-200">
                {listed.map((file) => (
                    <li key={file.id}>
                        <label className="flex cursor-pointer items-center gap-2.5 px-3 py-1.5 text-[13.5px] hover:bg-slate-50">
                            <input
                                type="checkbox"
                                className="h-4 w-4 shrink-0 cursor-pointer accent-slate-900"
                                checked={chosenIds.has(file.id)}
                                disabled={!chosenIds.has(file.id) && chosen.length >= MAX_DOCUMENTS}
                                onChange={() => onToggle(file)}
                            />
                            <span className="min-w-0 truncate" title={file.filename}>{file.filename}</span>
                        </label>
                    </li>
                ))}
                {files !== null && listed.length === 0 && <li className="px-3 py-3 text-[13px] text-slate-500">분석을 마친 파일이 없습니다.</li>}
            </ul>
        </fieldset>
    );
}

// 프로젝트의 태그를 켜고 끄는 단추들. 태그가 없으면 붙이는 곳을 알려 준다.
export function TagChoices({base, chosen, onToggle}: {base: string; chosen: string[]; onToggle: (tag: string) => void}) {
    const [tags, setTags] = useState<DocumentTag[] | null>(null);
    const [error, setError] = useState('');

    useEffect(() => {
        getJson<{items: DocumentTag[]}>(`${base}/tags`)
            .then((page) => setTags(page.items))
            .catch((failure) => setError(explain(failure)));
    }, [base]);

    return (
        <fieldset>
            <legend className="mb-1.5 text-[13px] font-medium text-slate-700">태그</legend>
            {error && <Notice kind="error">{error}</Notice>}
            {tags?.length === 0 && <p className="text-[13px] text-slate-500">붙인 태그가 없습니다. 파일 화면에서 파일을 골라 태그를 붙일 수 있습니다.</p>}
            <div className="flex max-h-28 flex-wrap gap-1.5 overflow-y-auto">
                {tags?.map(({tag, documents}) => {
                    const on = chosen.includes(tag);
                    return (
                        <button
                            key={tag}
                            type="button"
                            aria-pressed={on}
                            disabled={!on && chosen.length >= MAX_TAGS}
                            onClick={() => onToggle(tag)}
                            className={`inline-flex cursor-pointer items-center gap-1 rounded-md px-2 py-1 text-[12.5px] ring-1 ring-inset disabled:opacity-40 ${on ? 'bg-slate-900 text-white ring-slate-900' : 'bg-white text-slate-600 ring-slate-200 hover:bg-slate-50'}`}
                        >
                            {on && <CheckIcon size={12} />}
                            {tag}
                            <span className={on ? 'text-slate-300' : 'text-slate-400'}>{documents}</span>
                        </button>
                    );
                })}
            </div>
        </fieldset>
    );
}

// 범위를 고르는 대화상자의 내용. 적용을 눌러야 채팅에 반영된다.
function ScopeDialog({base, scope, onApply, onClose}: {base: string; scope: ChosenScope; onApply: (scope: ChosenScope) => void; onClose: () => void}) {
    const [draft, setDraft] = useState(scope);
    const reversed = draft.fromDate !== '' && draft.toDate !== '' && draft.fromDate > draft.toDate;

    // 파일 하나를 범위에 넣거나 뺀다.
    function toggleDocument(document: ScopeDocument) {
        setDraft((previous) => {
            const rest = previous.documents.filter((item) => item.id !== document.id);
            return {...previous, documents: rest.length < previous.documents.length ? rest : [...rest, document]};
        });
    }

    // 태그 하나를 범위에 넣거나 뺀다.
    function toggleTag(tag: string) {
        setDraft((previous) => {
            const rest = previous.tags.filter((item) => item !== tag);
            return {...previous, tags: rest.length < previous.tags.length ? rest : [...rest, tag]};
        });
    }

    return (
        <Modal
            open
            size="lg"
            title="검색 범위"
            description="고른 조건을 모두 만족하는 파일에서만 답을 찾습니다. 태그는 하나라도 붙어 있으면 됩니다."
            onClose={onClose}
            footer={
                <>
                    <Button onClick={() => setDraft(WHOLE_PROJECT)} disabled={isWholeProject(draft)}>모두 지우기</Button>
                    <Button kind="primary" onClick={() => onApply(draft)} disabled={reversed}>적용</Button>
                </>
            }
        >
            <div className="max-h-[60vh] space-y-5 overflow-y-auto p-0.5">
                <FileChoices base={base} chosen={draft.documents} onToggle={toggleDocument} />
                <TagChoices base={base} chosen={draft.tags} onToggle={toggleTag} />
                <div className="grid gap-3 sm:grid-cols-2">
                    <TextField label="올린 날짜(부터)" type="date" value={draft.fromDate} onChange={(event) => setDraft({...draft, fromDate: event.target.value})} />
                    <TextField label="올린 날짜(까지)" type="date" value={draft.toDate} onChange={(event) => setDraft({...draft, toDate: event.target.value})} />
                </div>
                {reversed && <Notice kind="error">시작 날짜가 끝 날짜보다 늦습니다.</Notice>}
            </div>
        </Modal>
    );
}

// 입력창 위에 지금 범위를 보여 주고, 누르면 대화상자를 연다.
export default function ScopePicker({base, scope, onChange, disabled}: {
    base: string;
    scope: ChosenScope;
    onChange: (scope: ChosenScope) => void;
    disabled: boolean;
}) {
    const [open, setOpen] = useState(false);
    const whole = isWholeProject(scope);

    // 대화상자에서 고른 범위를 반영하고 닫는다.
    function apply(chosen: ChosenScope) {
        onChange(chosen);
        setOpen(false);
    }

    return (
        <div className="flex min-w-0 items-center gap-1">
            <button
                type="button"
                disabled={disabled}
                onClick={() => setOpen(true)}
                title={whole ? '답을 찾을 파일을 좁힙니다' : scopeLabel(scope)}
                className={`inline-flex min-w-0 cursor-pointer items-center gap-1.5 rounded-md px-2 py-1 text-[12.5px] disabled:cursor-not-allowed disabled:opacity-50 ${whole ? 'text-slate-500 hover:bg-slate-100' : 'bg-slate-100 font-medium text-slate-800 hover:bg-slate-200'}`}
            >
                {scope.tags.length > 0 && scope.documents.length === 0 ? <TagIcon size={14} /> : <FileIcon size={14} />}
                <span className="truncate">검색 범위: {whole ? '프로젝트 전체' : scopeLabel(scope)}</span>
            </button>
            {!whole && (
                <button type="button" aria-label="검색 범위 지우기" title="프로젝트 전체에서 찾기" disabled={disabled} onClick={() => onChange(WHOLE_PROJECT)} className="cursor-pointer rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
                    <CloseIcon size={13} />
                </button>
            )}
            {open && <ScopeDialog base={base} scope={scope} onApply={apply} onClose={() => setOpen(false)} />}
        </div>
    );
}
