// 연관 키워드 화면: 문서에서 찾은 용어(두드러진 용어·자주 나온 용어)와, 원할 때만 부르는 LLM 제안을
// 구분해 보여 준다. 용어를 누르면 그 용어로 다시 찾는다.
import {type FormEvent, useCallback, useState} from 'react';

import {explain, sendJson} from '../api';
import {pageNumbersLabel} from '../sourceLabels';
import DocumentDrawer from '../components/DocumentDrawer';
import {SearchIcon, SparkIcon, TagIcon} from '../components/icons';
import {Button, Card, EmptyState, Loading, Notice, Tag, inputClass} from '../components/ui';
import type {DocumentTerm, Evidence, KeywordResponse, SuggestionResponse} from '../types';
import {projectApi, useProject} from './ProjectLayout';

// 근거 위치(파일·쪽) 목록을 보여 주고, 누르면 오른쪽 서랍에 그 문서를 연다.
function EvidenceList({evidence, onOpen}: {evidence: Evidence[]; onOpen: (item: Evidence) => void}) {
    return (
        <span className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-slate-500">
            <span className="text-slate-400">출처</span>
            {evidence.map((item) => (
                <button
                    type="button"
                    key={`${item.document_id}-${item.chunk_index}`}
                    onClick={() => onOpen(item)}
                    className="cursor-pointer rounded bg-slate-100 px-1.5 py-0.5 text-slate-600 transition hover:bg-slate-200 hover:text-slate-900"
                >
                    {item.filename}
                    {item.page_nos.length ? ` ${pageNumbersLabel(item.filename, item.page_nos)}` : ''}
                </button>
            ))}
        </span>
    );
}

// 용어 한 개의 막대 점수(근거 문단에 나온 비율·상대 점수)를 보여 준다.
function TermRow({term, best, onPick, onOpen}: {
    term: DocumentTerm;
    best: number;
    onPick: (value: string) => void;
    onOpen: (item: Evidence) => void;
}) {
    const width = Math.max(6, Math.round((term.score / (best || 1)) * 100));
    return (
        <li className="space-y-1.5 py-3">
            <div className="flex items-center gap-3">
                <button
                    type="button"
                    onClick={() => onPick(term.term)}
                    title={`'${term.term}'(으)로 다시 찾기`}
                    className="min-w-[7rem] cursor-pointer rounded-md bg-slate-100 px-3 py-1.5 text-left text-sm font-medium text-slate-800 transition hover:bg-slate-200"
                >
                    {term.term}
                </button>
                <span className="h-1.5 w-28 overflow-hidden rounded-full bg-slate-100" aria-hidden="true">
                    <span className="block h-full rounded-full bg-brand-500" style={{width: `${width}%`}} />
                </span>
                <span className="ml-auto text-xs whitespace-nowrap text-slate-500 tabular-nums">문단 {term.chunk_count}개</span>
            </div>
            <EvidenceList evidence={term.evidence} onOpen={onOpen} />
        </li>
    );
}

// 검색어로 문서 용어와 LLM 제안을 찾는다.
export default function KeywordsPage() {
    const project = useProject();
    const base = projectApi(project);
    const [query, setQuery] = useState('');
    const [terms, setTerms] = useState<KeywordResponse | null>(null);
    const [suggestions, setSuggestions] = useState<SuggestionResponse | null>(null);
    const [busy, setBusy] = useState<'terms' | 'suggestions' | null>(null);
    const [error, setError] = useState('');
    const [opened, setOpened] = useState<Evidence | null>(null);
    const closeDrawer = useCallback(() => setOpened(null), []);

    // 문서 용어를 찾는다.
    async function findTerms(text: string) {
        const trimmed = text.trim();
        if (!trimmed) {
            return;
        }
        setQuery(trimmed);
        setBusy('terms');
        setError('');
        setSuggestions(null);
        try {
            setTerms(await sendJson<KeywordResponse>('POST', `${base}/keywords`, {query: trimmed, size: 15}));
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setBusy(null);
        }
    }

    // 폼 제출을 문서 용어 찾기로 처리한다.
    function submit(event: FormEvent) {
        event.preventDefault();
        findTerms(query);
    }

    // 답변 모델에 연관어 제안을 요청한다(근거 확인 결과를 함께 보여 준다).
    async function suggest() {
        setBusy('suggestions');
        setError('');
        try {
            setSuggestions(await sendJson<SuggestionResponse>('POST', `${base}/keywords/suggestions`, {query: query.trim(), size: 10}));
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setBusy(null);
        }
    }

    const distinctive = terms?.terms.filter((term) => term.basis === 'distinctive') ?? [];
    const frequent = terms?.terms.filter((term) => term.basis === 'frequent') ?? [];
    return (
        <div className="space-y-5">
            <DocumentDrawer projectId={project.id} target={opened} onClose={closeDrawer} />
            <Card>
                <form onSubmit={submit} className="flex flex-wrap gap-2">
                    <div className="relative min-w-[16rem] flex-1">
                        <span className="pointer-events-none absolute inset-y-0 left-3 flex items-center text-slate-400"><SearchIcon size={16} /></span>
                        <input
                            aria-label="검색어"
                            placeholder="찾을 주제나 용어를 입력하세요"
                            value={query}
                            maxLength={300}
                            onChange={(event) => setQuery(event.target.value)}
                            className={`${inputClass} h-10 pl-9`}
                        />
                    </div>
                    <Button kind="primary" type="submit" className="h-10" icon={<TagIcon size={16} />} disabled={!query.trim() || busy !== null}>
                        문서 용어 찾기
                    </Button>
                    <Button className="h-10" onClick={suggest} icon={<SparkIcon size={16} />} disabled={!query.trim() || busy !== null}>
                        LLM 제안 받기
                    </Button>
                </form>
                <p className="mt-3 text-xs text-slate-500">
                    문서 용어는 검색으로 찾은 문단에서 통계적으로 고른 말입니다. 함께 쓰였다는 뜻일 뿐 사실 관계를 뜻하지 않습니다.
                </p>
            </Card>
            <Notice kind="error">{error}</Notice>
            {busy && <Loading>{busy === 'terms' ? '문서 용어를 찾는 중입니다.' : '모델에 제안을 요청하는 중입니다. 수십 초 걸릴 수 있습니다.'}</Loading>}
            {!terms && !busy && !error && (
                <Card>
                    <EmptyState icon={<TagIcon size={22} />} title="검색어를 입력해 연관 용어를 찾아보세요">
                        문서에 함께 나오는 용어와 출처 위치를 보여 줍니다.
                    </EmptyState>
                </Card>
            )}
            {terms && (
                <div className="grid gap-5 xl:grid-cols-2">
                    <Card title="두드러진 용어" description={`근거 문단 ${terms.source_chunks}개에서 프로젝트 전체보다 유난히 많이 나온 말`}>
                        {distinctive.length === 0 ? (
                            <p className="text-sm text-slate-500">
                                없음 · 문서가 적으면 비교할 대상이 없어 이 목록이 비고, 자주 나온 용어로 대신 보여 줍니다.
                            </p>
                        ) : (
                            <ul className="divide-y divide-slate-100">
                                {distinctive.map((term) => (
                                    <TermRow key={term.term} term={term} best={distinctive[0].score} onPick={findTerms} onOpen={setOpened} />
                                ))}
                            </ul>
                        )}
                    </Card>
                    <Card title="자주 나온 용어" description="근거 문단 여러 곳에 반복해 나온 말(막대는 나온 문단 비율)">
                        {frequent.length === 0 ? (
                            <p className="text-sm text-slate-500">두드러진 용어로 충분해 따로 채우지 않았습니다.</p>
                        ) : (
                            <ul className="divide-y divide-slate-100">
                                {frequent.map((term) => (
                                    <TermRow key={term.term} term={term} best={1} onPick={findTerms} onOpen={setOpened} />
                                ))}
                            </ul>
                        )}
                    </Card>
                </div>
            )}
            {suggestions && (
                <Card title="LLM 제안" description="모델이 제안한 용어입니다. 문서에서 글자 그대로 찾은 경우만 근거를 붙입니다.">
                    {suggestions.suggestions.length === 0 && <p className="text-sm text-slate-500">제안이 없습니다.</p>}
                    <ul className="grid gap-3 md:grid-cols-2">
                        {suggestions.suggestions.map((item) => (
                            <li key={item.term} className="space-y-1.5 rounded-lg border border-slate-200/80 p-3">
                                <div className="flex flex-wrap items-center gap-2">
                                    <span className="font-semibold text-slate-900">{item.term}</span>
                                    {item.counterpart && <span className="text-xs text-slate-500">↔ {item.counterpart}</span>}
                                    <Tag tone={item.in_documents ? 'green' : 'slate'}>{item.in_documents ? '문서에서 확인' : '문서에 없음'}</Tag>
                                </div>
                                <p className="text-sm text-slate-600">{item.reason}</p>
                                <EvidenceList evidence={item.evidence} onOpen={setOpened} />
                            </li>
                        ))}
                    </ul>
                </Card>
            )}
        </div>
    );
}
