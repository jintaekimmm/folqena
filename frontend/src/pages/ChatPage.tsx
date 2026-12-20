// 채팅 화면: 왼쪽은 내 대화 목록, 오른쪽은 질문·답변과 인용 출처. 이어서 물으면 서버가 이전 대화를
// 참고해 검색용 질문을 만든다. 답변·문서 이름은 텍스트로만 표시한다(HTML로 해석하지 않음).
// 답변 모델이 없어 근거 문단만 보여 주는 상태면 위쪽에 안내를 띄운다(닫기·다시 보지 않기).
// 답변은 간단한 Markdown으로 그리고 본문의 [S1]을 누르면 그 출처를 연다. 답변마다 복사, 마지막 답변에는
// 다시 묻기가 있다. 답변마다 좋음·나쁨으로 평가할 수 있다. 답을 받는 동안 보내기 버튼이 멈춤 버튼으로 바뀐다(멈추면 그 질문은 저장되지 않는다).
// 입력창 위에서 답을 찾을 파일 범위와 에이전트를 고르면 그 설정으로 묻고, 답에도 적는다. 답하는 동안 진행 단계를 보여 준다.
// 멈춘 뒤에는 서버가 모델 호출을 정리했다고 알려 줄 때까지 보내기·다시 묻기를 막는다.
import {type FormEvent, type KeyboardEvent, type MouseEvent, useCallback, useEffect, useLayoutEffect, useRef, useState} from 'react';
import {Link, useLocation, useNavigate, useParams} from 'react-router';

import {useAuth} from '../auth';

import {ApiError, explain, getJson, postEventStream, sendJson} from '../api';
import {pageNumbersLabel} from '../sourceLabels';
import {useToast} from '../components/toast';
import AnswerRating from '../components/AnswerRating';
import AnswerText from '../components/AnswerText';
import DocumentDrawer, {type DocumentTarget} from '../components/DocumentDrawer';
import {ChatIcon, ChevronRightIcon, CloseIcon, CopyIcon, FileIcon, MenuIcon, PlusIcon, RefreshIcon, SendIcon, StopIcon} from '../components/icons';
import {useOpenAppMenu} from '../components/Layout';
import {ConfirmDialog} from '../components/overlay';
import ScopePicker, {type ChosenScope, WHOLE_PROJECT, scopeLabel, scopeOfMessage, scopeRequest} from '../components/ScopePicker';
import {MODE_LABELS, Notice, Tag, compactSelectClass, formatTime, linkButtonClass} from '../components/ui';
import type {Agent, AnswerStatusView, Conversation, ConversationDetail, Message, Page, SourceView} from '../types';
import {projectApi, useProject} from './ProjectLayout';

const EXAMPLE_QUESTIONS = ['이 문서들의 핵심 내용을 요약해 줘', '주요 일정과 기한을 알려 줘', '예산이나 금액이 나오는 부분을 찾아 줘'];
const CONVERSATION_PAGE = 30;
// 멈춤 API를 다시 부르는 최대 횟수. 서버는 한 번에 최대 10초 기다리므로 약 200초(모델 호출 시간 제한 180초 이상)다.
const STOP_ROUNDS = 20;

// 멈춤 API를 불러 서버가 답변 작업을 취소·정리할 때까지 기다린다. 아직 정리 중(running)이면 다시 부른다.
// 정해 둔 횟수 안에 끝나지 않으면 STOP_TIMEOUT 오류를 던진다.
async function waitAnswerStopped(path: string): Promise<void> {
    for (let round = 0; round < STOP_ROUNDS; round += 1) {
        const result = await sendJson<{running: boolean}>('POST', path);
        if (!result.running) {
            return;
        }
    }
    throw new ApiError('STOP_TIMEOUT', 0);
}

// 답변 모델 안내를 숨긴 기록의 저장 키. "다시 보지 않기"는 사용자별로 이 브라우저에 계속 남고(localStorage),
// "닫기"는 이 탭을 닫을 때까지만 남는다(sessionStorage). 이유(꺼짐·모델 없음)가 바뀌면 다시 보인다.
function noticeKey(userId: string, reason: string): string {
    return `folqena.answer-model-notice.${userId}.${reason}`;
}

// 저장소에서 숨김 기록을 읽는다. 사생활 보호 모드 등으로 저장소를 쓸 수 없으면 숨기지 않은 것으로 본다.
function noticeHidden(storage: () => Storage, key: string): boolean {
    try {
        return storage().getItem(key) === 'hidden';
    } catch {
        return false;
    }
}

// 숨김 기록을 저장한다. 저장하지 못하면 이번 화면에서만 숨긴다.
function hideNotice(storage: () => Storage, key: string): void {
    try {
        storage().setItem(key, 'hidden');
    } catch {
        // 저장소를 쓸 수 없는 브라우저: 화면 상태로만 숨긴다.
    }
}

// 답변 모델이 없어 문서 문단만 보여 준다는 안내. 시스템 관리자에게는 답변 모델 화면으로 가는 링크를 준다.
function AnswerModelNotice({status, userId, isSystemAdmin}: {status: AnswerStatusView; userId: string; isSystemAdmin: boolean}) {
    const reason = status.reason ?? 'ready';
    const key = noticeKey(userId, reason);
    const [hidden, setHidden] = useState(
        () => noticeHidden(() => window.localStorage, key) || noticeHidden(() => window.sessionStorage, key),
    );

    if (status.model_ready || hidden) {
        return null;
    }

    // 이 탭에서만 숨긴다.
    function close() {
        hideNotice(() => window.sessionStorage, key);
        setHidden(true);
    }

    // 이 브라우저에서 이 사용자에게 다시 보이지 않게 한다.
    function never() {
        hideNotice(() => window.localStorage, key);
        setHidden(true);
    }

    const disabled = status.reason === 'answers_disabled';
    return (
        <div role="note" aria-label="답변 모델 안내" className="relative rounded-lg border border-amber-200 bg-amber-50/70 px-4 py-3.5 pr-11 text-[13.5px] text-amber-900">
            <p className="font-semibold">{disabled ? '이 서버는 답변 기능이 꺼져 있습니다' : '답변 모델이 아직 연결되지 않았습니다'}</p>
            <p className="mt-1 leading-relaxed text-amber-800">
                지금은 질문과 관련된 문서 문단을 찾아 그대로 보여 줍니다. 내용을 문장으로 정리한 답변을 받으려면{' '}
                {disabled
                    ? '서버 설정에서 답변 기능을 켜야 합니다.'
                    : '답변 모델(Ollama·OpenAI 호환 서버·OpenAI API·Claude API)을 등록해야 합니다.'}
                {' '}
                {isSystemAdmin && !disabled ? '' : '시스템 관리자에게 요청하세요.'}
            </p>
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
                {isSystemAdmin && !disabled && (
                    <Link to="/admin/models" className={linkButtonClass('secondary', 'sm')}>답변 모델 등록하기</Link>
                )}
                <button type="button" onClick={never} className="cursor-pointer py-1 text-[12.5px] text-amber-800 underline underline-offset-2 hover:text-amber-950">
                    다시 보지 않기
                </button>
            </div>
            <button type="button" aria-label="안내 닫기" onClick={close} className="absolute top-2.5 right-2.5 flex h-7 w-7 cursor-pointer items-center justify-center rounded-md text-amber-700 transition hover:bg-amber-100">
                <CloseIcon size={15} />
            </button>
        </div>
    );
}

// 답변에서 그 출처 번호([S1])를 단 줄만 모은다. 출처 번호가 하나도 없는 답변이면 답변 전체를 쓴다.
// 다른 출처의 숫자가 이 출처의 표 칸과 잘못 맞지 않도록 범위를 줄이는 것이다.
function citingLines(answer: string, sourceId: string): string {
    const lines = answer.split('\n');
    const marker = `[${sourceId}]`;
    if (!lines.some((line) => /\[S\d{1,3}\]/.test(line))) {
        return answer;
    }
    return lines.filter((line) => line.includes(marker)).join('\n');
}

// 인용 출처 한 개를 파일·쪽·제목 경로로 보여 주고, 누르면 오른쪽 서랍에 분석 결과를 연다.
function Citation({source, onOpen}: {source: SourceView; onOpen: (source: SourceView) => void}) {
    const pages = pageNumbersLabel(source.filename, source.page_nos);
    const heading = source.heading_path.join(' › ');
    return (
        <li>
            <button
                type="button"
                onClick={() => onOpen(source)}
                className="group flex w-full cursor-pointer items-start gap-2 rounded-md border border-slate-200 bg-white px-2.5 py-2 text-left text-xs transition hover:border-slate-300 hover:bg-slate-50"
            >
                <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-slate-600">{source.source_id}</span>
                <span className="min-w-0">
                    <span className="flex items-center gap-1 font-medium text-slate-800 group-hover:text-slate-950">
                        <FileIcon size={12} />
                        <span className="truncate">{source.filename}</span>
                    </span>
                    {(pages || heading) && (
                        <span className="mt-0.5 block truncate text-slate-500">{[pages, heading].filter(Boolean).join(' · ')}</span>
                    )}
                    {source.excerpt && <span className="mt-1 block leading-relaxed whitespace-pre-wrap text-slate-700">{source.excerpt}</span>}
                </span>
            </button>
        </li>
    );
}

// 질문 말풍선: 대화 기둥의 오른쪽에 붙고 기둥 폭의 3/4까지 넓어진다(ChatGPT·Claude와 같은 배치).
function Question({text, pending = false}: {text: string; pending?: boolean}) {
    return (
        <div className="flex justify-end">
            <p className={`max-w-[75%] rounded-3xl px-5 py-2.5 text-[15px] leading-7 whitespace-pre-wrap text-slate-900 ${pending ? 'bg-slate-100/70 text-slate-600' : 'bg-slate-100'}`}>
                {text}
            </p>
        </div>
    );
}


// 답변 아래 요약 줄: 인용 수, 근거 문단 수, 대화 응답, 또는 근거 부족.
// 모델에 준 검색 결과 수는 인용과 헷갈려 보여 주지 않는다.
function turnSummary(message: Message): string {
    if (message.status === 'answered') {
        return `인용 ${message.citations.length}개`;
    }
    if (message.status === 'sources_only') {
        return `답변 모델 없음 · 관련 문단 ${message.citations.length}개`;
    }
    if (message.status === 'conversation') {
        return '대화 응답 · 인용 없음';
    }
    return '근거 부족';
}

// 답변 본문 글자색: 답변은 기본, 근거 문단만 보여 줄 때는 회색 안내, 근거 부족은 주황.
const ANSWER_TONES: Record<Message['status'], string> = {
    answered: 'text-slate-900',
    sources_only: 'text-slate-600',
    insufficient_evidence: 'text-amber-800',
    conversation: 'text-slate-900',
};

// 답변 아래 작은 글자 버튼(복사·다시 묻기).
const TURN_ACTION = 'inline-flex cursor-pointer items-center gap-1 rounded-md px-1.5 py-0.5 text-slate-500 transition hover:bg-slate-100 hover:text-slate-900';

// 질문과 답변 한 쌍을 보여 준다. 모델 없이 근거 문단만 있으면 출처를 한 줄에 하나씩 발췌와 함께 보여 준다.
// onAskAgain이 있으면(마지막 답변, 질문할 수 있는 상태) 같은 질문을 다시 보내는 버튼을 보인다.
function Turn({message, ratingPath, onRated, onOpen, onCopy, onAskAgain}: {
    message: Message;
    // 평가 API 경로. 보관한 프로젝트처럼 평가할 수 없으면 없다.
    ratingPath?: string;
    onRated: (message: Message) => void;
    onOpen: (target: DocumentTarget) => void;
    onCopy: (text: string) => void;
    onAskAgain?: (question: string, scope: ChosenScope, agentId: string) => void;
}) {
    const sourcesOnly = message.status === 'sources_only';
    // 답변 방식(RAG·Agentic) 표시는 문서를 근거로 답한 경우에만 붙인다.
    const showMode = !sourcesOnly && message.status !== 'conversation';

    // 출처를 서랍으로 연다. 모델 답변이면 그 출처 번호를 단 답변 줄을 함께 넘겨 같은 값의 표 칸을 표시하게 한다.
    function openSource(source: SourceView) {
        onOpen(sourcesOnly ? source : {...source, answer_text: citingLines(message.answer, source.source_id)});
    }

    // 본문의 [S1]을 누르면 같은 번호의 인용 출처를 연다. 인용 목록에 없는 번호는 무시한다.
    function openCited(sourceId: string) {
        const source = message.citations.find((item) => item.source_id === sourceId);
        if (source) {
            openSource(source);
        }
    }

    return (
        <div className="space-y-6">
            <Question text={message.question} />
            {/* 답변은 아이콘 없이 기둥 왼쪽 끝(입력창 왼쪽 끝)에서 시작한다. */}
            <div>
                <div className="min-w-0 space-y-3">
                    <AnswerText text={message.answer} className={ANSWER_TONES[message.status]} onCite={openCited} />
                    {message.citations.length > 0 && (
                        <ul className={sourcesOnly ? 'grid gap-1.5' : 'grid gap-1.5 sm:grid-cols-2'}>
                            {message.citations.map((source) => (
                                <Citation key={`${message.id}-${source.source_id}`} source={source} onOpen={openSource} />
                            ))}
                        </ul>
                    )}
                    <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-2 text-xs text-slate-500">
                        {showMode && <Tag tone={message.mode === 'agentic' ? 'violet' : 'slate'}>{MODE_LABELS[message.mode]}</Tag>}
                        {message.agent && <Tag tone="blue">{message.agent.name}</Tag>}
                        <span>{turnSummary(message)}</span>
                        {message.scope && <span title="질문할 때 고른 검색 범위">· 범위: {scopeLabel(scopeOfMessage(message.scope))}</span>}
                        {message.search_question && <span title="이전 대화를 참고해 다시 쓴 검색어">· 검색어: {message.search_question}</span>}
                        {message.searches.length > 0 && <span>· 추가 검색: {message.searches.join(' / ')}</span>}
                        {message.expanded_terms?.length > 0 && <span title="동의어 사전·검색어 확장으로 함께 찾은 말">· 함께 찾은 말: {message.expanded_terms.join(', ')}</span>}
                        <span className="ml-auto flex items-center gap-0.5">
                            {ratingPath && <AnswerRating message={message} path={ratingPath} onChange={onRated} />}
                            <button type="button" className={TURN_ACTION} onClick={() => onCopy(message.answer)} aria-label="답변 복사">
                                <CopyIcon size={13} />
                                복사
                            </button>
                            {onAskAgain && (
                                <button type="button" className={TURN_ACTION} onClick={() => onAskAgain(message.question, scopeOfMessage(message.scope), message.agent?.id ?? '')} aria-label="같은 질문 다시 묻기">
                                    <RefreshIcon size={13} />
                                    다시 묻기
                                </button>
                            )}
                        </span>
                    </div>
                </div>
            </div>
        </div>
    );
}

// 서버가 알려 준 진행 단계를 화면 문구로 바꾼다.
function stepLabel(step: {kind: string; query?: string}): string {
    if (step.kind === 'search') {
        return `"${step.query ?? ''}"(으)로 다시 찾는 중입니다.`;
    }
    return step.kind === 'read' ? '찾은 문단의 앞뒤를 읽는 중입니다.' : '찾은 근거로 답을 쓰는 중입니다.';
}

// 답변 요청 하나에 보낼 내용.
interface AnswerRequest {
    question: string;
    scope: ChosenScope;
    // 빈 글자면 에이전트 없이 묻는다.
    agentId: string;
}

// 질문을 스트림 API로 보내고 미리 보기 글자를 onPreview, 진행 단계를 onStep으로 넘긴 뒤, 저장된 최종 메시지를 돌려준다.
// 미리 보기는 인용 확인 전 글자라서 화면은 최종 메시지로 바꿔 보여 준다.
async function streamAnswer(
    path: string, request: AnswerRequest, onPreview: (text: string) => void, onStep: (label: string) => void, signal: AbortSignal,
): Promise<Message> {
    let finalMessage: Message | null = null;
    let failure: ApiError | null = null;
    await postEventStream(path, {question: request.question, scope: scopeRequest(request.scope), agent_id: request.agentId || null}, (event) => {
        if (event.name === 'delta') {
            onPreview((event.data as {text: string}).text);
        } else if (event.name === 'step') {
            onStep(stepLabel(event.data as {kind: string; query?: string}));
        } else if (event.name === 'done') {
            finalMessage = event.data as Message;
        } else if (event.name === 'error') {
            const detail = event.data as {code: string | null; status: number};
            failure = new ApiError(detail.code ?? `HTTP_${detail.status}`, detail.status);
        }
    }, signal);
    if (failure) {
        throw failure;
    }
    if (!finalMessage) {
        throw new ApiError('STREAM_INCOMPLETE', 0);
    }
    return finalMessage;
}

// 답이 오는 동안 받은 미리 보기 글자를 보여 준다(인용 확인 전이라 출처 표시는 누를 수 없다).
function StreamingAnswer({text}: {text: string}) {
    return (
        <div>
            <div className="min-w-0">
                <AnswerText text={text} className="text-slate-900" />
                <p className="mt-1.5 text-xs text-slate-500">답변을 받는 중입니다. 끝나면 인용을 확인해 다시 표시합니다.</p>
            </div>
        </div>
    );
}

// 답을 기다리는 동안 보이는 점 세 개와 진행 단계. 단계를 받기 전에는 일반 안내를 보인다.
function Typing({step}: {step: string}) {
    return (
        <div>
            <div className="py-2.5">
                <div className="flex items-center gap-1 text-slate-400">
                    <span className="typing-dot h-2 w-2 rounded-full bg-current" />
                    <span className="typing-dot h-2 w-2 rounded-full bg-current" />
                    <span className="typing-dot h-2 w-2 rounded-full bg-current" />
                </div>
                <p className="mt-1.5 text-xs text-slate-500">{step || '문서에서 근거를 찾아 답하는 중입니다. 수십 초 걸릴 수 있습니다.'}</p>
            </div>
        </div>
    );
}

// 대화 목록·선택한 대화·질문 입력을 보여 준다.
export default function ChatPage() {
    const project = useProject();
    const base = `${projectApi(project)}/conversations`;
    const {conversationId} = useParams();
    const navigate = useNavigate();

    const [conversations, setConversations] = useState<Conversation[]>([]);
    const [conversationTotal, setConversationTotal] = useState(0);
    const [loadingMore, setLoadingMore] = useState(false);
    const [messages, setMessages] = useState<Message[]>([]);
    const [question, setQuestion] = useState('');
    // 다음 질문에 쓸 검색 범위. 보낸 뒤에도 유지하고, 프로젝트를 옮기면 전체로 되돌린다.
    const [scope, setScope] = useState<ChosenScope>(WHOLE_PROJECT);
    const [pending, setPending] = useState<string | null>(null);
    // 답을 받는 중인 질문을 보낸 대화(새 대화 화면에서 보냈으면 null). 그 대화를 보고 있을 때만 받는 중 표시를 그린다.
    const [pendingOrigin, setPendingOrigin] = useState<string | null>(null);
    // 받는 중인 답변 요청을 멈출 때 쓴다.
    const answerAbort = useRef<AbortController | null>(null);
    // 받는 중인 답변을 저장할 대화(대화를 만들기 전이면 null). 멈춤 API 주소에 쓴다.
    const answerTarget = useRef<string | null>(null);
    // 멈춘 답변을 서버가 정리하는 중인지. 정리가 끝날 때까지 새 질문을 보내지 않는다.
    const [stopping, setStopping] = useState(false);
    const [preview, setPreview] = useState('');
    // 받는 중인 답변의 진행 단계 문구.
    const [step, setStep] = useState('');
    const [agents, setAgents] = useState<Agent[]>([]);
    // 다음 질문에 쓸 에이전트. 빈 글자면 쓰지 않는다.
    const [agentId, setAgentId] = useState('');
    const [error, setError] = useState('');
    const [opened, setOpened] = useState<DocumentTarget | null>(null);
    const [removing, setRemoving] = useState<Conversation | null>(null);
    // 좁은 화면에서 대화 목록 덮개를 열었는지.
    const [listOpen, setListOpen] = useState(false);
    const openAppMenu = useOpenAppMenu();
    const toast = useToast();
    const bottomRef = useRef<HTMLDivElement>(null);
    const questionRef = useRef<HTMLTextAreaElement>(null);
    // 지금 화면에 보이는 대화. 답이 끝났을 때 사용자가 다른 대화로 옮겼는지 확인한다(질문 당시 값과 비교).
    const viewedConversation = useRef<string | null>(conversationId ?? null);
    useEffect(() => {
        viewedConversation.current = conversationId ?? null;
    }, [conversationId]);
    const closeDrawer = useCallback(() => setOpened(null), []);
    const location = useLocation();
    const handedOver = useRef(false);
    const {user} = useAuth();
    const [answerStatus, setAnswerStatus] = useState<AnswerStatusView | null>(null);
    const statusUrl = `${projectApi(project)}/answer-status`;

    // 이 프로젝트의 채팅이 답변 모델로 답하는지 읽는다. 읽지 못하면 안내를 띄우지 않는다(채팅은 그대로 쓸 수 있다).
    useEffect(() => {
        let current = true;
        getJson<AnswerStatusView>(statusUrl)
            .then((status) => {
                if (current) {
                    setAnswerStatus(status);
                }
            })
            .catch(() => undefined);
        return () => {
            current = false;
        };
    }, [statusUrl]);

    // 고를 수 있는 에이전트를 읽는다. 읽지 못하면 고르는 칸을 보이지 않는다(채팅은 그대로 쓸 수 있다).
    const agentsUrl = `${projectApi(project)}/agents`;
    useEffect(() => {
        let current = true;
        setAgentId('');
        setAgents([]);
        getJson<{items: Agent[]}>(agentsUrl)
            .then((page) => {
                if (current) {
                    setAgents(page.items);
                }
            })
            .catch(() => undefined);
        return () => {
            current = false;
        };
    }, [agentsUrl]);

    // 대화 목록을 다시 읽는다.
    const loadList = useCallback(async () => {
        try {
            const page = await getJson<Page<Conversation>>(`${base}?limit=${CONVERSATION_PAGE}`);
            setConversations(page.items);
            setConversationTotal(page.total);
        } catch (failure) {
            setError(explain(failure));
        }
    }, [base]);

    // 이미 보인 대화 다음부터 한 쪽을 더 읽어 목록 뒤에 붙인다.
    async function loadMore() {
        setLoadingMore(true);
        try {
            const page = await getJson<Page<Conversation>>(`${base}?offset=${conversations.length}&limit=${CONVERSATION_PAGE}`);
            setConversations((current) => [...current, ...page.items.filter((item) => !current.some((known) => known.id === item.id))]);
            setConversationTotal(page.total);
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setLoadingMore(false);
        }
    }

    useEffect(() => {
        loadList();
    }, [loadList]);

    useEffect(() => {
        let current = true;
        setMessages([]);
        setError('');
        if (!conversationId) {
            return;
        }

        // 선택한 대화의 메시지를 읽는다. 다른 대화로 바뀐 뒤 온 응답은 버린다.
        async function loadConversation() {
            try {
                const detail = await getJson<ConversationDetail>(`${base}/${conversationId}`);
                if (current) {
                    setMessages(detail.messages);
                }
            } catch (failure) {
                if (current) {
                    setError(explain(failure));
                }
            }
        }

        loadConversation();
        return () => {
            current = false;
        };
    }, [base, conversationId]);

    useEffect(() => {
        bottomRef.current?.scrollIntoView({block: 'end'});
    }, [messages, pending, preview]);

    // 질문 입력창 높이를 글 줄 수에 맞춘다(최대 높이는 max-h 클래스가 막고 그 뒤로는 스크롤).
    useLayoutEffect(() => {
        const textarea = questionRef.current;
        if (!textarea) {
            return;
        }
        textarea.style.height = 'auto';
        textarea.style.height = `${textarea.scrollHeight}px`;
    }, [question]);

    // 질문을 보낸다. 대화가 없으면 먼저 만들고, 답이 끝났을 때 아직 새 대화 화면이면 그 대화로 이동한다.
    // 답을 받는 사이 다른 대화로 옮겼으면 그 화면에 답을 붙이지 않는다(답은 서버의 원래 대화에 저장된다).
    async function ask(text: string, chosenScope: ChosenScope = scope, chosenAgent: string = agentId) {
        const trimmed = text.trim();
        if (!trimmed || pending || stopping) {
            return;
        }
        const origin = conversationId ?? null;
        const abort = new AbortController();
        answerAbort.current = abort;
        setError('');
        setPending(trimmed);
        setPendingOrigin(origin);
        setPreview('');
        setStep('');
        setQuestion('');
        try {
            let targetId = origin;
            if (!targetId) {
                const created = await sendJson<Conversation>('POST', base);
                targetId = created.id;
            }
            answerTarget.current = targetId;
            const message = await streamAnswer(`${base}/${targetId}/messages/stream`, {question: trimmed, scope: chosenScope, agentId: chosenAgent}, (text) => setPreview((previous) => previous + text), setStep, abort.signal);
            const stillViewingOrigin = viewedConversation.current === origin;
            if (stillViewingOrigin && origin !== null) {
                // 목록 새로 읽기를 기다리지 않는다. 기다리면 그동안 저장된 메시지와 받는 중 표시가
                // 함께 보여 같은 질문·답이 두 번 보인다. 붙이기와 표시 지우기(finally)는 한 번에 그려진다.
                setMessages((previous) => [...previous, message]);
                void loadList();
            } else if (stillViewingOrigin) {
                navigate(`/projects/${project.id}/chat/${targetId}`);
                await loadList();
            } else {
                await loadList();
            }
        } catch (failure) {
            if (abort.signal.aborted) {
                // 멈춘 질문은 서버에 저장되지 않는다. 고쳐 보낼 수 있게 질문을 입력창에 되돌린다.
                // 멈춤 안내는 서버 정리가 끝난 뒤 stopAnswer가 띄운다.
                void loadList();
            } else {
                setError(explain(failure));
            }
            if (viewedConversation.current === origin) {
                setQuestion(trimmed);
            }
        } finally {
            answerAbort.current = null;
            answerTarget.current = null;
            setPending(null);
            setPendingOrigin(null);
            setPreview('');
        }
    }

    // 개요 화면에서 넘겨준 질문(location.state.ask)이 있으면 새 대화로 한 번만 보낸다.
    // 뒤로 가기로 다시 보내지 않도록 state를 먼저 지운다.
    useEffect(() => {
        const state = location.state as {ask?: string} | null;
        if (handedOver.current || !state?.ask || conversationId) {
            return;
        }
        handedOver.current = true;
        navigate('.', {replace: true, state: null});
        ask(state.ask);
        // 화면이 처음 열릴 때 한 번만 본다(이후 state·대화 변화에는 다시 보내지 않는다).
    }, []);

    // 받는 중인 답변 요청을 끊고, 서버가 모델 호출 자리를 놓을 때까지 멈춤 API로 기다린다.
    // 그동안 stopping으로 보내기·다시 묻기를 막는다(바로 다시 물으면 Gateway 호출 제한에 걸린다).
    // 대화를 만들기 전에 멈췄으면 서버에 답변 작업이 없으므로 기다리지 않는다.
    // 멈추면 같은 자리에 보내기 버튼이 나타나므로, 이 클릭이 폼 제출로 이어지지 않게 기본 동작을 막는다.
    async function stopAnswer(event: MouseEvent<HTMLButtonElement>) {
        event.preventDefault();
        const target = answerTarget.current;
        setStopping(true);
        answerAbort.current?.abort();
        try {
            if (target) {
                await waitAnswerStopped(`${base}/${target}/messages/stop`);
            }
            toast('info', '답변 받기를 멈췄습니다.');
        } catch {
            toast('error', '서버가 답변을 다 멈췄는지 확인하지 못했습니다. 잠시 뒤 다시 질문하세요.');
        } finally {
            setStopping(false);
        }
    }

    // 답변을 클립보드에 복사한다. 복사하지 못하면(권한 거부 등) 오류 안내를 띄운다.
    async function copyAnswer(text: string) {
        try {
            await navigator.clipboard.writeText(text);
            toast('success', '답변을 복사했습니다.');
        } catch {
            toast('error', '답변을 복사하지 못했습니다. 브라우저의 클립보드 권한을 확인하세요.');
        }
    }

    // 평가를 바꾼 메시지를 목록에서 바꿔 끼운다.
    function replaceMessage(changed: Message) {
        setMessages((previous) => previous.map((item) => (item.id === changed.id ? changed : item)));
    }

    // 폼 제출을 질문 보내기로 처리한다.
    function submit(event: FormEvent) {
        event.preventDefault();
        ask(question);
    }

    // Enter로 보내고 Shift+Enter로 줄을 바꾼다(한글 조합 중에는 보내지 않는다).
    function handleKey(event: KeyboardEvent<HTMLTextAreaElement>) {
        if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            ask(question);
        }
    }

    // 확인 대화상자에서 고른 대화를 지우고, 보고 있던 대화면 새 대화 화면으로 돌아간다.
    async function remove() {
        const target = removing;
        if (!target) {
            return;
        }
        setRemoving(null);
        try {
            await sendJson('DELETE', `${base}/${target.id}`);
            if (target.id === conversationId) {
                navigate(`/projects/${project.id}/chat`);
            }
            await loadList();
            toast('success', '대화를 삭제했습니다.');
        } catch (failure) {
            setError(explain(failure));
        }
    }

    useEffect(() => {
        setScope(WHOLE_PROJECT);
    }, [project.id]);

    const currentTitle = conversations.find((item) => item.id === conversationId)?.title ?? '새 대화';
    // 받는 중인 답이 지금 보는 대화의 것인지. 다른 대화의 것이면 받는 중 표시 대신 안내 한 줄만 보인다.
    const pendingHere = pending !== null && pendingOrigin === (conversationId ?? null);

    // 대화 목록(넓은 화면은 왼쪽 패널, 좁은 화면은 위 막대 버튼으로 여는 덮개).
    const conversationList = (
        <div className="flex h-full flex-col">
            <div className="flex items-center gap-2 p-3">
                {/* 넓은 화면에서는 앱 메뉴를 접어 두고 이 버튼으로 연다(좁은 화면은 위 막대의 메뉴 버튼). */}
                <button
                    type="button"
                    aria-label="앱 메뉴 열기"
                    title="앱 메뉴"
                    onClick={openAppMenu}
                    className="hidden h-8.5 w-8.5 shrink-0 cursor-pointer items-center justify-center rounded-md text-slate-600 ring-1 ring-inset ring-slate-200 hover:bg-white hover:text-slate-900 lg:inline-flex"
                >
                    <MenuIcon size={18} />
                </button>
                <Link to={`/projects/${project.id}/chat`} onClick={() => setListOpen(false)} className={`${linkButtonClass('primary')} min-w-0 flex-1`}>
                    <PlusIcon size={16} />
                    새 대화
                </Link>
            </div>
            <p className="px-5 pt-1 pb-2 text-[12px] font-medium text-slate-400">내 대화</p>
            <ul className="flex-1 space-y-0.5 overflow-y-auto px-3 pb-3" aria-label="내 대화">
                {conversations.map((item) => (
                    <li key={item.id} className="group flex items-center gap-1">
                        <Link
                            to={`/projects/${project.id}/chat/${item.id}`}
                            onClick={() => setListOpen(false)}
                            className={`min-w-0 flex-1 cursor-pointer rounded-md px-2.5 py-2 text-[13.5px] transition-colors ${item.id === conversationId ? 'bg-slate-900/[.06] font-medium text-slate-950' : 'text-slate-700 hover:bg-slate-900/[.04]'}`}
                        >
                            <span className="block truncate">{item.title}</span>
                            <span className="block text-[11.5px] text-slate-400">{formatTime(item.updated_at)}</span>
                        </Link>
                        <button
                            type="button"
                            aria-label={`${item.title} 대화 삭제`}
                            onClick={() => setRemoving(item)}
                            className="cursor-pointer rounded-md p-1.5 text-slate-300 opacity-0 transition group-hover:opacity-100 hover:bg-red-50 hover:text-red-500 focus:opacity-100"
                        >
                            <CloseIcon size={14} />
                        </button>
                    </li>
                ))}
                {conversations.length === 0 && <li className="px-2.5 py-1 text-[12.5px] text-slate-400">아직 대화가 없습니다.</li>}
                {conversations.length < conversationTotal && (
                    <li>
                        <button
                            type="button"
                            onClick={loadMore}
                            disabled={loadingMore}
                            className="w-full rounded-md px-2.5 py-2 text-[12.5px] font-medium text-slate-500 hover:bg-slate-900/[.04] hover:text-slate-800 disabled:text-slate-300"
                        >
                            {loadingMore ? '불러오는 중…' : `이전 대화 더 보기 (${(conversationTotal - conversations.length).toLocaleString('ko-KR')}개 남음)`}
                        </button>
                    </li>
                )}
            </ul>
        </div>
    );

    return (
        <div className="flex h-full">
            <ConfirmDialog
                open={removing !== null}
                title="대화를 삭제할까요?"
                description={`'${removing?.title ?? ''}' 대화의 질문과 답변이 모두 삭제됩니다. 되돌릴 수 없습니다.`}
                confirmLabel="삭제"
                danger
                onConfirm={remove}
                onClose={() => setRemoving(null)}
            />
            <DocumentDrawer projectId={project.id} target={opened} onClose={closeDrawer} />
            <aside className="hidden w-64 shrink-0 border-r border-slate-200 bg-slate-50/60 md:block">{conversationList}</aside>
            {/* 좁은 화면의 대화 목록 덮개도 앱 메뉴처럼 배경은 서서히, 패널은 왼쪽에서 미끄러져 열고 닫는다. */}
            <div className={`fixed inset-0 z-40 md:hidden ${listOpen ? '' : 'pointer-events-none'}`} inert={!listOpen}>
                <button
                    type="button"
                    aria-label="대화 목록 닫기"
                    tabIndex={-1}
                    className={`absolute inset-0 cursor-default bg-slate-900/30 transition-opacity duration-[350ms] ease-[cubic-bezier(0.4,0,0.2,1)] motion-reduce:transition-none ${listOpen ? 'opacity-100' : 'opacity-0'}`}
                    onClick={() => setListOpen(false)}
                />
                <aside
                    className={`absolute inset-y-0 left-0 w-72 bg-white transition-[translate,box-shadow] duration-[350ms] ease-[cubic-bezier(0.4,0,0.2,1)] motion-reduce:transition-none ${listOpen ? 'translate-x-0 shadow-xl' : '-translate-x-full shadow-none'}`}
                >
                    {conversationList}
                </aside>
            </div>
            <section className="flex min-w-0 flex-1 flex-col">
                <header className="flex h-12 shrink-0 items-center gap-2 border-b border-slate-200 px-4 text-[13px]">
                    <button type="button" onClick={() => setListOpen(true)} className="rounded-md px-2 py-1 font-medium text-slate-600 hover:bg-slate-100 md:hidden">
                        대화 목록
                    </button>
                    <nav aria-label="경로" className="flex min-w-0 items-center gap-1 text-slate-500">
                        <Link to={`/projects/${project.id}`} className="max-w-[12rem] truncate hover:text-slate-900">{project.name}</Link>
                        <ChevronRightIcon size={13} className="shrink-0 text-slate-300" />
                        <span className="truncate font-medium text-slate-800">{currentTitle}</span>
                    </nav>
                </header>
                <div className="flex-1 overflow-y-auto" aria-live="polite">
                    <div className="mx-auto max-w-[49rem] space-y-10 px-4 py-8 sm:px-6">
                        {answerStatus && user && (
                            <AnswerModelNotice key={answerStatus.reason ?? 'ready'} status={answerStatus} userId={user.id} isSystemAdmin={user.is_system_admin} />
                        )}
                        {messages.length === 0 && !pendingHere && (
                            <div className="flex flex-col items-center pt-[12vh] text-center">
                                <span className="flex h-11 w-11 items-center justify-center rounded-lg border border-slate-200 bg-white text-slate-700">
                                    <ChatIcon size={22} />
                                </span>
                                <p className="mt-4 text-[22px] font-semibold tracking-tight text-slate-900">무엇이든 물어보세요</p>
                                <p className="mt-1.5 max-w-lg text-[14px] text-slate-500">
                                    {project.name}의 문서를 근거로 답하고 출처를 함께 보여 줍니다. 이어서 물으면 앞 대화를 참고합니다.
                                </p>
                                <div className="mt-6 flex flex-wrap justify-center gap-2">
                                    {EXAMPLE_QUESTIONS.map((example) => (
                                        <button
                                            key={example}
                                            type="button"
                                            onClick={() => ask(example)}
                                            className="cursor-pointer rounded-md border border-slate-200 bg-white px-3 py-1.5 text-[13px] text-slate-600 transition hover:bg-slate-50 hover:text-slate-900"
                                        >
                                            {example}
                                        </button>
                                    ))}
                                </div>
                            </div>
                        )}
                        {messages.map((message, index) => (
                            <Turn
                                key={message.id}
                                message={message}
                                ratingPath={project.archived_at === null ? `${base}/${conversationId}/messages/${message.id}/rating` : undefined}
                                onRated={replaceMessage}
                                onOpen={setOpened}
                                onCopy={copyAnswer}
                                onAskAgain={index === messages.length - 1 && pending === null && !stopping && project.archived_at === null ? ask : undefined}
                            />
                        ))}
                        {pending && pendingHere && (
                            <div className="space-y-6">
                                <Question text={pending} pending />
                                {preview ? <StreamingAnswer text={preview} /> : <Typing step={step} />}
                            </div>
                        )}
                        <div ref={bottomRef} />
                    </div>
                </div>
                <form onSubmit={submit} className="mx-auto w-full max-w-[49rem] space-y-2 px-4 pb-5 sm:px-6">
                    <Notice kind="error">{error}</Notice>
                    {stopping && (
                        <p role="status" className="text-center text-[12.5px] text-slate-500">답변을 멈추는 중입니다. 정리가 끝나면 다시 질문할 수 있습니다.</p>
                    )}
                    {pending !== null && !pendingHere && (
                        <p role="status" className="text-center text-[12.5px] text-slate-500">다른 대화에서 답변을 받는 중입니다. 끝나면 질문할 수 있습니다.</p>
                    )}
                    <div className="flex flex-wrap items-center gap-2">
                        {agents.length > 0 && (
                            <select
                                aria-label="에이전트"
                                title={agents.find((agent) => agent.id === agentId)?.description || '답할 에이전트를 고릅니다'}
                                value={agentId}
                                disabled={project.archived_at !== null}
                                onChange={(event) => setAgentId(event.target.value)}
                                className={`${compactSelectClass} max-w-[14rem]`}
                            >
                                <option value="">에이전트 없음</option>
                                {agents.map((agent) => <option key={agent.id} value={agent.id}>{agent.name}</option>)}
                            </select>
                        )}
                        <ScopePicker base={projectApi(project)} scope={scope} onChange={setScope} disabled={project.archived_at !== null} />
                    </div>
                    <div className="flex items-end gap-2 rounded-3xl border border-slate-200 bg-white p-2 pl-3 shadow-[0_2px_8px_-2px_rgb(9_9_11/.08)] focus-within:border-slate-400 focus-within:shadow-[0_0_0_3px_rgb(9_9_11/.06)]">
                        <textarea
                            ref={questionRef}
                            id="question"
                            aria-label="질문"
                            rows={1}
                            maxLength={1000}
                            value={question}
                            onChange={(event) => setQuestion(event.target.value)}
                            onKeyDown={handleKey}
                            disabled={project.archived_at !== null}
                            placeholder={project.archived_at !== null ? '보관한 프로젝트에서는 질문할 수 없습니다' : '질문을 입력하세요'}
                            className="max-h-48 min-h-[2.75rem] flex-1 resize-none border-0 bg-transparent px-2.5 py-2.5 text-[15px] focus:outline-none"
                        />
                        {/* 멈춤·보내기 버튼은 key로 다른 요소로 그린다. 같은 요소를 재사용하면 멈춤 클릭 도중
                            type이 submit으로 바뀌어 같은 질문이 다시 보내질 수 있다. */}
                        {pendingHere ? (
                            <button
                                key="stop"
                                type="button"
                                aria-label="답변 멈추기"
                                title="답변 멈추기"
                                onClick={stopAnswer}
                                className="flex h-10 w-10 shrink-0 cursor-pointer items-center justify-center rounded-full bg-slate-900 text-white transition hover:bg-slate-800"
                            >
                                <StopIcon size={15} weight="fill" />
                            </button>
                        ) : (
                            <button
                                key="send"
                                type="submit"
                                aria-label="보내기"
                                disabled={!question.trim() || pending !== null || stopping || project.archived_at !== null}
                                className="flex h-10 w-10 shrink-0 cursor-pointer items-center justify-center rounded-full bg-slate-900 text-white transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-slate-400"
                            >
                                <SendIcon size={17} />
                            </button>
                        )}
                    </div>
                    <p className="text-center text-[11.5px] text-slate-400">Enter 보내기 · Shift+Enter 줄바꿈 · 답변은 문서 근거로 만들며 출처를 눌러 확인할 수 있습니다.</p>
                </form>
            </section>
        </div>
    );
}
