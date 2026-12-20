// 검색 확인 화면(프로젝트 관리자): 질문이 어떤 문단을 몇 위로 찾았는지 검색 방식별로 보고, 문서가 검색용
// 문단으로 어떻게 나뉘었는지 순서대로 본다. 사용자가 평가한 질문과 답도 여기서 보고 바로 검색을 확인한다. 답이 이상할 때 문서 분석·나누기·검색 중 어디가 문제인지 찾는 데 쓴다.
import {type FormEvent, useCallback, useEffect, useState} from 'react';

import {explain, explainCode, getJson, sendJson} from '../api';
import {RATING_REASONS} from '../components/AnswerRating';
import DocumentDrawer, {type DocumentTarget} from '../components/DocumentDrawer';
import ScopePicker, {type ChosenScope, WHOLE_PROJECT, scopeLabel, scopeOfMessage, scopeRequest} from '../components/ScopePicker';
import {FileIcon, SearchIcon} from '../components/icons';
import {Button, Card, EmptyState, Loading, Notice, Pagination, Tag, Td, Th, compactSelectClass, formatTime, inputClass, useDebounced} from '../components/ui';
import {pageNumbersLabel} from '../sourceLabels';
import type {ChunkPage, ChunkPlacement, DocumentPage, InspectedChunk, Message, RatedAnswerPage, SearchChunk, SearchInspection} from '../types';
import {projectApi, useProject} from './ProjectLayout';

const CHUNK_PAGE = 20;
const RATED_PAGE = 20;
// 접힌 본문의 줄 수를 넘을 만한 글자 수. 이보다 길면 펼치기 버튼을 둔다.
const LONG_BODY = 240;
const KIND_LABELS: Record<string, string> = {table: '표', text: '본문'};

// 문단의 파일·쪽·제목 경로와 본문. 본문은 접어 보이고, 출처를 누르면 원문 위치를 연다.
function ChunkText({chunk, showFilename, onOpen}: {chunk: SearchChunk; showFilename: boolean; onOpen: (target: DocumentTarget) => void}) {
    const [expanded, setExpanded] = useState(false);
    const pages = pageNumbersLabel(chunk.filename, chunk.page_nos);

    return (
        <div className="min-w-0 space-y-1">
            <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-500">
                <Tag tone="slate">{KIND_LABELS[chunk.kind] ?? chunk.kind}</Tag>
                <button type="button" onClick={() => onOpen(chunk)} title="원문 위치 열기" className="cursor-pointer font-medium text-slate-700 underline-offset-2 hover:underline">
                    {[showFilename ? chunk.filename : '', pages, `문단 ${chunk.chunk_index + 1}`].filter(Boolean).join(' · ')}
                </button>
                {chunk.heading_path.length > 0 && <span>{chunk.heading_path.join(' › ')}</span>}
                <span className="tabular-nums">{chunk.body.length.toLocaleString()}자</span>
            </p>
            <p className={`text-[13.5px] leading-relaxed break-words whitespace-pre-wrap text-slate-800 ${expanded ? '' : 'line-clamp-4'}`}>{chunk.body}</p>
            {chunk.body.length > LONG_BODY && (
                <button type="button" onClick={() => setExpanded(!expanded)} className="cursor-pointer text-xs text-slate-500 underline hover:text-slate-900">
                    {expanded ? '접기' : '전체 보기'}
                </button>
            )}
        </div>
    );
}

// 한 검색 방식의 순위와 점수. 후보에 없으면 줄표를 보인다.
function PlacementCell({placement}: {placement: ChunkPlacement | null}) {
    if (!placement) {
        return <Td className="text-center text-slate-300">—</Td>;
    }
    return (
        <Td className="text-center whitespace-nowrap tabular-nums">
            <span className="block font-medium text-slate-900">{placement.rank}위</span>
            <span className="block text-xs text-slate-400">{placement.score.toFixed(3)}</span>
        </Td>
    );
}

// 질문을 나눈 말, 더한 동의어와 방식별 순위표.
function InspectionResult({inspection, onOpen}: {inspection: SearchInspection; onOpen: (target: DocumentTarget) => void}) {
    return (
        <Card
            padded={false}
            title={`후보 문단 ${inspection.chunks.length}개`}
            description="방식마다 50개까지 찾아 합친 목록입니다. 채팅은 결합 순위가 높은 문단부터 근거로 씁니다."
        >
            <div className="space-y-1.5 px-5 py-4 text-[13px] text-slate-600">
                <p>키워드로 찾은 말: {inspection.tokens.length > 0 ? inspection.tokens.join(', ') : '없음'}</p>
                {inspection.synonyms.length > 0 && <p>더한 동의어: {inspection.synonyms.join(', ')}</p>}
                {inspection.excluded > 0 && <p>이전 분석 결과 등이라 뺀 문단: {inspection.excluded}개</p>}
                {inspection.semantic_error && (
                    <Notice kind="warning">의미 검색에 실패해 키워드 순위만 보여 줍니다. {explainCode(inspection.semantic_error)}</Notice>
                )}
            </div>
            {inspection.chunks.length === 0 ? (
                <EmptyState icon={<SearchIcon size={22} weight="duotone" />} title="찾은 문단이 없습니다">질문이나 검색 범위를 바꿔 보세요.</EmptyState>
            ) : (
                <div className="overflow-x-auto">
                    <table className="w-full" id="inspection">
                        <thead>
                            <tr>
                                <Th className="text-center">결합</Th>
                                <Th className="text-center">키워드</Th>
                                <Th className="text-center">의미</Th>
                                <Th>문단</Th>
                            </tr>
                        </thead>
                        <tbody>
                            {inspection.chunks.map((chunk: InspectedChunk) => (
                                <tr key={`${chunk.document_id}-${chunk.chunk_index}`} className="align-top">
                                    <PlacementCell placement={chunk.hybrid} />
                                    <PlacementCell placement={chunk.keyword} />
                                    <PlacementCell placement={chunk.vector} />
                                    <Td><ChunkText chunk={chunk} showFilename onOpen={onOpen} /></Td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
            )}
        </Card>
    );
}

// 확인할 질문과 그 질문의 검색 범위.
interface CheckedQuestion {
    query: string;
    scope: ChosenScope;
}

// 질문을 넣어 방식별 순위를 보는 부분. initial은 평가받은 답변에서 넘겨받은 질문이다.
function QuestionCheck({base, initial, onOpen}: {base: string; initial: CheckedQuestion; onOpen: (target: DocumentTarget) => void}) {
    const [query, setQuery] = useState(initial.query);
    const [scope, setScope] = useState<ChosenScope>(initial.scope);
    const [inspection, setInspection] = useState<SearchInspection | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    // 질문을 보내 방식별 순위를 받는다.
    async function inspect(event: FormEvent) {
        event.preventDefault();
        setBusy(true);
        setError('');
        setInspection(null);
        try {
            setInspection(await sendJson<SearchInspection>('POST', `${base}/search/inspection`, {query: query.trim(), scope: scopeRequest(scope)}));
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setBusy(false);
        }
    }

    return (
        <div className="space-y-5">
            <Card>
                <form onSubmit={inspect} className="space-y-2">
                    <div className="flex flex-wrap gap-2">
                        <input aria-label="확인할 질문" placeholder="채팅에서 물은 질문을 그대로 넣어 보세요" value={query} maxLength={500} onChange={(event) => setQuery(event.target.value)} className={`${inputClass} h-10 min-w-[16rem] flex-1`} />
                        <Button kind="primary" type="submit" className="h-10" icon={<SearchIcon size={16} />} disabled={!query.trim() || busy}>확인</Button>
                    </div>
                    <ScopePicker base={base} scope={scope} onChange={setScope} disabled={busy} />
                </form>
            </Card>
            <Notice kind="error">{error}</Notice>
            {busy && <Loading>문단을 찾는 중입니다.</Loading>}
            {inspection && <InspectionResult inspection={inspection} onOpen={onOpen} />}
        </div>
    );
}

// 파일을 골라 검색용 문단을 순서대로 보는 부분.
function DocumentCheck({base, onOpen}: {base: string; onOpen: (target: DocumentTarget) => void}) {
    const [query, setQuery] = useState('');
    const searchText = useDebounced(query.trim());
    const [files, setFiles] = useState<DocumentPage | null>(null);
    const [documentId, setDocumentId] = useState('');
    const [offset, setOffset] = useState(0);
    const [page, setPage] = useState<ChunkPage | null>(null);
    const [error, setError] = useState('');

    // 분석을 마친 파일을 이름으로 찾는다. 늦게 온 이전 결과는 버린다.
    useEffect(() => {
        let current = true;
        const params = new URLSearchParams({state: 'done', limit: '20'});
        if (searchText) {
            params.set('q', searchText);
        }
        getJson<DocumentPage>(`${base}/documents?${params}`)
            .then((loaded) => current && setFiles(loaded))
            .catch((failure) => current && setError(explain(failure)));
        return () => {
            current = false;
        };
    }, [base, searchText]);

    // 고른 파일의 문단을 한 쪽씩 읽는다.
    useEffect(() => {
        if (!documentId) {
            return;
        }
        let current = true;
        setError('');
        getJson<ChunkPage>(`${base}/documents/${documentId}/chunks?offset=${offset}&limit=${CHUNK_PAGE}`)
            .then((loaded) => current && setPage(loaded))
            .catch((failure) => {
                if (current) {
                    setPage(null);
                    setError(explain(failure));
                }
            });
        return () => {
            current = false;
        };
    }, [base, documentId, offset]);

    // 다른 파일을 고르면 첫 문단부터 본다.
    function choose(id: string) {
        setDocumentId(id);
        setOffset(0);
        setPage(null);
    }

    return (
        <div className="grid gap-5 lg:grid-cols-[18rem_1fr]">
            <Card title="파일">
                <input type="search" aria-label="파일 이름 찾기" placeholder="파일 이름" value={query} maxLength={100} onChange={(event) => setQuery(event.target.value)} className={inputClass} />
                <ul className="mt-3 space-y-0.5">
                    {files?.items.map((file) => (
                        <li key={file.id}>
                            <button type="button" aria-pressed={file.id === documentId} onClick={() => choose(file.id)} title={file.filename} className={`w-full cursor-pointer truncate rounded-md px-2.5 py-1.5 text-left text-[13.5px] ${file.id === documentId ? 'bg-slate-900/[.06] font-medium text-slate-950' : 'text-slate-700 hover:bg-slate-50'}`}>
                                {file.filename}
                            </button>
                        </li>
                    ))}
                    {files?.items.length === 0 && <li className="text-[13px] text-slate-500">분석을 마친 파일이 없습니다.</li>}
                </ul>
            </Card>
            <div className="space-y-5">
                <Notice kind="error">{error}</Notice>
                {!documentId && <Card><EmptyState icon={<FileIcon size={22} weight="duotone" />} title="파일을 고르세요">검색용으로 나눈 문단을 순서대로 보여 줍니다.</EmptyState></Card>}
                {documentId && !page && !error && <Loading>문단을 불러오는 중입니다.</Loading>}
                {page && (
                    <Card padded={false} title={`문단 ${page.total.toLocaleString()}개`}>
                        {page.total === 0 && <p className="px-5 pb-5 text-sm text-slate-500">아직 검색에 쓸 문단이 없습니다. 분석이 막 끝났다면 잠시 뒤 다시 확인하세요.</p>}
                        <ul aria-label="검색용 문단" className="divide-y divide-slate-100">
                            {page.items.map((chunk) => (
                                <li key={chunk.chunk_index} className="px-5 py-3"><ChunkText chunk={chunk} showFilename={false} onOpen={onOpen} /></li>
                            ))}
                        </ul>
                        <Pagination total={page.total} offset={page.offset} limit={page.limit} onChange={setOffset} />
                    </Card>
                )}
            </div>
        </div>
    );
}

// 사용자가 평가한 질문과 답을 최근 순으로 보는 부분. 질문한 사람은 보이지 않는다.
function RatedAnswers({base, onCheck}: {base: string; onCheck: (question: CheckedQuestion) => void}) {
    const [value, setValue] = useState<'' | 'good' | 'bad'>('bad');
    const [offset, setOffset] = useState(0);
    const [page, setPage] = useState<RatedAnswerPage | null>(null);
    const [error, setError] = useState('');

    useEffect(() => {
        let current = true;
        const params = new URLSearchParams({offset: String(offset), limit: String(RATED_PAGE)});
        if (value) {
            params.set('value', value);
        }
        getJson<RatedAnswerPage>(`${base}/rated-answers?${params}`)
            .then((loaded) => current && setPage(loaded))
            .catch((failure) => current && setError(explain(failure)));
        return () => {
            current = false;
        };
    }, [base, value, offset]);

    // 대화에서 다시 쓴 검색어가 있으면 실제로 검색한 그 글로 확인한다.
    function check(message: Message) {
        onCheck({query: message.search_question ?? message.question, scope: scopeOfMessage(message.scope)});
    }

    return (
        <Card
            padded={false}
            title="평가받은 답변"
            description={page ? `좋음 ${page.counts.good}개 · 나쁨 ${page.counts.bad}개` : undefined}
            actions={
                <select aria-label="평가 거르기" value={value} onChange={(event) => {setValue(event.target.value as typeof value); setOffset(0);}} className={compactSelectClass}>
                    <option value="bad">나쁨</option>
                    <option value="good">좋음</option>
                    <option value="">모두</option>
                </select>
            }
        >
            <Notice kind="error">{error}</Notice>
            {!page && !error && <div className="px-5"><Loading>평가를 불러오는 중입니다.</Loading></div>}
            {page?.items.length === 0 && <EmptyState icon={<SearchIcon size={22} weight="duotone" />} title="평가받은 답변이 없습니다">채팅에서 답변 아래 엄지 버튼을 누르면 여기에 보입니다.</EmptyState>}
            <ul aria-label="평가받은 답변" className="divide-y divide-slate-100">
                {page?.items.map((message) => (
                    <li key={message.id} className="space-y-2 px-5 py-4">
                        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                            <Tag tone={message.rating?.value === 'good' ? 'green' : 'amber'}>{message.rating?.value === 'good' ? '좋음' : '나쁨'}</Tag>
                            {message.rating?.reason && <span>{RATING_REASONS[message.rating.reason]}</span>}
                            {message.rating && <span>{formatTime(message.rating.rated_at)}</span>}
                            {message.scope && <span>범위: {scopeLabel(scopeOfMessage(message.scope))}</span>}
                            <Button size="sm" className="ml-auto" icon={<SearchIcon size={14} />} onClick={() => check(message)}>검색 확인</Button>
                        </div>
                        <p className="font-medium break-words text-slate-900">{message.question}</p>
                        <p className="line-clamp-4 text-[13.5px] break-words whitespace-pre-wrap text-slate-700">{message.answer}</p>
                        {message.rating?.comment && <p className="rounded-md bg-slate-50 px-3 py-2 text-[13px] break-words text-slate-700">의견: {message.rating.comment}</p>}
                    </li>
                ))}
            </ul>
            {page && <Pagination total={page.total} offset={page.offset} limit={page.limit} onChange={setOffset} />}
        </Card>
    );
}

// 세 부분을 탭으로 나눠 보인다.
export default function SearchCheckPage() {
    const project = useProject();
    const base = projectApi(project);
    const [view, setView] = useState<'question' | 'document' | 'rated'>('question');
    const [question, setQuestion] = useState<CheckedQuestion>({query: '', scope: WHOLE_PROJECT});
    const [opened, setOpened] = useState<DocumentTarget | null>(null);
    const closeDrawer = useCallback(() => setOpened(null), []);

    // 평가받은 답변의 질문을 질문 확인 탭으로 넘긴다.
    function checkQuestion(chosen: CheckedQuestion) {
        setQuestion(chosen);
        setView('question');
    }

    return (
        <div className="space-y-5">
            <DocumentDrawer projectId={project.id} target={opened} onClose={closeDrawer} />
            <div role="tablist" aria-label="확인 방법" className="inline-flex gap-1 rounded-lg bg-slate-100 p-1 text-[13px]">
                {([['question', '질문으로 확인'], ['document', '문서별 문단'], ['rated', '평가받은 답변']] as const).map(([name, label]) => (
                    <button key={name} type="button" role="tab" aria-selected={view === name} onClick={() => setView(name)} className={`cursor-pointer rounded-md px-3 py-1 font-medium ${view === name ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-500 hover:text-slate-800'}`}>
                        {label}
                    </button>
                ))}
            </div>
            {view === 'question' && <QuestionCheck base={base} initial={question} onOpen={setOpened} />}
            {view === 'document' && <DocumentCheck base={base} onOpen={setOpened} />}
            {view === 'rated' && <RatedAnswers base={base} onCheck={checkQuestion} />}
        </div>
    );
}
