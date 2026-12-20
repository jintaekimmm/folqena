// 문서 비교 화면: 같은 프로젝트의 두 파일을 골라 바뀐 곳을 조·문단·표 행 단위로 보여 준다.
// 고른 파일은 주소(before·after)에 담아 새로고침하거나 주소를 공유해도 같은 비교를 연다.
// 비교는 서버가 저장된 분석 결과로 계산한다(모델을 쓰지 않는다). 출처를 누르면 원본 쪽을 서랍으로 연다.
import {useEffect, useMemo, useState} from 'react';
import {Link, useSearchParams} from 'react-router';

import {explain, getJson} from '../api';
import DocumentDrawer, {type DocumentTarget} from '../components/DocumentDrawer';
import {BackIcon, CheckIcon, CompareIcon, SearchIcon} from '../components/icons';
import {Button, Card, EmptyState, Loading, Notice, Tag, Td, Th, formatTime, inputClass, linkButtonClass, useDebounced} from '../components/ui';
import {pageNumbersLabel} from '../sourceLabels';
import {type TextPart, diffWords} from '../textDiff';
import type {Comparison, ComparisonChange, ComparisonSource, DocumentPage, DocumentStatus} from '../types';
import {FileBadge} from './FilesPage';
import {projectApi, useProject} from './ProjectLayout';

type Side = 'before' | 'after';

const SIDE_LABELS: Record<Side, string> = {before: '이전 문서', after: '이후 문서'};
// 파일 찾기에서 한 번에 보여 주는 수. 더 있으면 이름으로 좁힌다.
const CHOICES = 8;

// 바뀐 곳의 종류를 이름표로 보여 준다.
function ChangeTag({change}: {change: ComparisonChange}) {
    if (!change.before) {
        return <Tag tone="green">추가</Tag>;
    }
    if (!change.after) {
        return <Tag tone="amber">삭제</Tag>;
    }
    return <Tag tone="blue">변경</Tag>;
}

// 글 조각을 그린다. 달라진 낱말만 배경색으로 강조한다.
function Parts({parts, tone}: {parts: TextPart[]; tone: string}) {
    return (
        <>
            {parts.map((part, index) => (part.changed ? <mark key={index} className={`rounded-sm px-0.5 text-inherit ${tone}`}>{part.text}</mark> : <span key={index}>{part.text}</span>))}
        </>
    );
}

// 한쪽 글과 출처 버튼을 그린다. 글이 없으면 줄표만 보여 준다.
function ChangeText({parts, tone, source, filename, onOpen}: {
    parts: TextPart[];
    tone: string;
    source: ComparisonSource;
    filename: string;
    onOpen: () => void;
}) {
    if (!parts.length) {
        return <span className="text-slate-400">—</span>;
    }
    return (
        <>
            <p className="leading-relaxed break-words whitespace-pre-wrap text-slate-800"><Parts parts={parts} tone={tone} /></p>
            <button type="button" onClick={onOpen} className="mt-1 cursor-pointer text-xs font-medium text-brand-700 hover:underline">
                {pageNumbersLabel(filename, source.page_nos) || '원문 보기'}
            </button>
        </>
    );
}

// 비교할 파일 하나를 고르는 칸. 고른 파일이 있으면 이름과 바꾸기 버튼을, 없으면 이름 찾기와 목록을 보여 준다.
function DocumentPicker({side, base, chosen, excluded, onChoose, onClear}: {
    side: Side;
    base: string;
    chosen: DocumentStatus | null;
    excluded: string | null;
    onChoose: (item: DocumentStatus) => void;
    onClear: () => void;
}) {
    const [query, setQuery] = useState('');
    const [choices, setChoices] = useState<DocumentPage | null>(null);
    const [error, setError] = useState('');
    const searchText = useDebounced(query.trim());
    const choosing = chosen === null;

    useEffect(() => {
        if (!choosing) {
            return;
        }
        let current = true;
        const params = new URLSearchParams({state: 'done', limit: String(CHOICES)});
        if (searchText) {
            params.set('q', searchText);
        }
        getJson<DocumentPage>(`${base}/documents?${params}`)
            .then((loaded) => {
                if (current) {
                    setChoices(loaded);
                    setError('');
                }
            })
            .catch((failure) => {
                if (current) {
                    setError(explain(failure));
                }
            });
        return () => {
            current = false;
        };
    }, [base, choosing, searchText]);

    const items = choices?.items.filter((item) => item.id !== excluded) ?? [];
    return (
        <section aria-label={SIDE_LABELS[side]} className="min-w-0 flex-1">
            <h3 className="mb-1.5 text-[12.5px] font-medium text-slate-500">{SIDE_LABELS[side]}</h3>
            {chosen ? (
                <div className="flex items-center gap-3 rounded-lg border border-slate-200 px-3 py-2.5">
                    <FileBadge filename={chosen.filename} />
                    <span className="min-w-0 flex-1">
                        <span className="block text-sm font-medium break-all text-slate-900">{chosen.filename}</span>
                        <span className="block text-xs text-slate-500">{formatTime(chosen.created_at)} 업로드</span>
                    </span>
                    <Button size="sm" aria-label={`${SIDE_LABELS[side]} 바꾸기`} onClick={onClear}>바꾸기</Button>
                </div>
            ) : (
                <div className="rounded-lg border border-slate-200 p-2">
                    <label className="relative block">
                        <span className="sr-only">{SIDE_LABELS[side]} 이름 찾기</span>
                        <SearchIcon size={15} className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-slate-400" />
                        <input type="search" value={query} maxLength={100} onChange={(event) => setQuery(event.target.value)} placeholder="파일 이름" className={`${inputClass} pl-8`} />
                    </label>
                    {error && <p role="alert" className="px-1 pt-2 text-xs text-red-600">{error}</p>}
                    {choices && items.length === 0 && <p className="px-1 pt-2 text-xs text-slate-500">고를 수 있는 분석 완료 파일이 없습니다.</p>}
                    <ul className="mt-1 max-h-60 overflow-y-auto">
                        {items.map((item) => (
                            <li key={item.id}>
                                <button type="button" onClick={() => onChoose(item)} className="flex w-full cursor-pointer items-center gap-2.5 rounded-md px-1.5 py-1.5 text-left hover:bg-slate-50">
                                    <FileBadge filename={item.filename} />
                                    <span className="min-w-0 flex-1">
                                        <span className="block truncate text-[13px] text-slate-800">{item.filename}</span>
                                        <span className="block text-xs text-slate-500">{formatTime(item.created_at)} 업로드</span>
                                    </span>
                                </button>
                            </li>
                        ))}
                    </ul>
                    {choices && choices.total > CHOICES && <p className="px-1 pt-1 text-xs text-slate-500">최근 파일 {CHOICES}개입니다. 더 있으면 이름으로 찾으세요.</p>}
                </div>
            )}
        </section>
    );
}

// 바뀐 곳 표를 그린다. 낱말 강조는 결과가 바뀔 때만 다시 계산한다.
function ChangeTable({comparison, onOpen}: {comparison: Comparison; onOpen: (target: DocumentTarget) => void}) {
    const rows = useMemo(
        () => comparison.changes.map((change) => ({change, parts: diffWords(change.before, change.after)})),
        [comparison],
    );

    // 바뀐 글의 원본 위치를 서랍으로 연다.
    function open(side: Side, change: ComparisonChange) {
        const source = side === 'before' ? change.before_source : change.after_source;
        onOpen({
            document_id: comparison[side].id,
            filename: comparison[side].filename,
            page_nos: source.page_nos,
            source_refs: source.source_refs,
            heading_path: change.section ? [change.section] : [],
        });
    }

    return (
        <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] table-fixed" id="comparison">
                <thead>
                    <tr>
                        <Th className="w-[20%]">항목</Th>
                        <Th className="w-[40%]">이전</Th>
                        <Th className="w-[40%]">이후</Th>
                    </tr>
                </thead>
                <tbody>
                    {rows.map(({change, parts}, index) => (
                        <tr key={index} className="align-top">
                            <Td className="!align-top">
                                <ChangeTag change={change} />
                                <span className="mt-1 block font-medium break-words text-slate-900">{change.section || '(제목 없음)'}</span>
                            </Td>
                            <Td className="!align-top">
                                <ChangeText parts={parts.before} tone="bg-red-100" source={change.before_source} filename={comparison.before.filename} onOpen={() => open('before', change)} />
                            </Td>
                            <Td className="!align-top">
                                <ChangeText parts={parts.after} tone="bg-emerald-100" source={change.after_source} filename={comparison.after.filename} onOpen={() => open('after', change)} />
                            </Td>
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
    );
}

// 주소의 두 문서 ID로 파일 정보와 비교 결과를 읽어 보여 준다.
export default function ComparePage() {
    const project = useProject();
    const base = projectApi(project);
    const [params, setParams] = useSearchParams();
    const beforeId = params.get('before');
    const afterId = params.get('after');
    const [chosen, setChosen] = useState<Record<string, DocumentStatus>>({});
    const [comparison, setComparison] = useState<Comparison | null>(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState('');
    const [target, setTarget] = useState<DocumentTarget | null>(null);

    // 주소로 바로 들어왔을 때 고른 파일의 이름과 업로드 시각을 읽는다.
    useEffect(() => {
        let current = true;
        for (const id of [beforeId, afterId]) {
            if (id && !chosen[id]) {
                getJson<DocumentStatus>(`${base}/documents/${encodeURIComponent(id)}`)
                    .then((item) => {
                        if (current) {
                            setChosen((known) => ({...known, [id]: item}));
                        }
                    })
                    .catch((failure) => {
                        if (current) {
                            setError(explain(failure));
                        }
                    });
            }
        }
        return () => {
            current = false;
        };
    }, [base, beforeId, afterId, chosen]);

    // 두 파일이 정해지면 비교한다. 그사이 다른 파일을 고르면 늦게 온 결과는 버린다.
    useEffect(() => {
        setComparison(null);
        setError('');
        if (!beforeId || !afterId) {
            return;
        }
        let current = true;
        setLoading(true);
        getJson<Comparison>(`${base}/comparison?${new URLSearchParams({before: beforeId, after: afterId})}`)
            .then((loaded) => {
                if (current) {
                    setComparison(loaded);
                }
            })
            .catch((failure) => {
                if (current) {
                    setError(explain(failure));
                }
            })
            .finally(() => {
                if (current) {
                    setLoading(false);
                }
            });
        return () => {
            current = false;
            setLoading(false);
        };
    }, [base, beforeId, afterId]);

    // 주소의 한쪽 문서를 바꾼다. id가 null이면 비워서 다시 고르게 한다.
    function choose(side: Side, id: string | null) {
        const next = new URLSearchParams(params);
        if (id) {
            next.set(side, id);
        } else {
            next.delete(side);
        }
        setParams(next, {replace: true});
    }

    // 고른 파일을 기억하고 주소에 담는다.
    function chooseItem(side: Side, item: DocumentStatus) {
        setChosen((known) => ({...known, [item.id]: item}));
        choose(side, item.id);
    }

    // 이전 문서와 이후 문서를 서로 바꾼다.
    function swap() {
        if (beforeId && afterId) {
            setParams({before: afterId, after: beforeId}, {replace: true});
        }
    }

    // 주소의 ID에 해당하는 파일 정보. 아직 읽지 못했으면 null이다.
    function chosenItem(id: string | null): DocumentStatus | null {
        return id ? chosen[id] ?? null : null;
    }

    const unchecked = comparison?.unchecked_tables ?? [];
    return (
        <div className="space-y-5">
            <DocumentDrawer projectId={project.id} target={target} onClose={() => setTarget(null)} />
            <Link to="../files" relative="path" className={linkButtonClass('ghost', 'sm')}>
                <BackIcon size={14} />
                파일 목록
            </Link>
            <Card title="문서 비교" description="두 파일에서 바뀐 조·문단·표 행을 찾습니다. 조 번호만 밀렸거나 띄어쓰기·문장부호만 다른 곳은 빼고 보여 줍니다.">
                <div className="flex flex-col gap-3 md:flex-row md:items-start">
                    <DocumentPicker side="before" base={base} chosen={chosenItem(beforeId)} excluded={afterId} onChoose={(item) => chooseItem('before', item)} onClear={() => choose('before', null)} />
                    <Button size="sm" icon={<CompareIcon size={14} />} disabled={!beforeId || !afterId} onClick={swap} className="md:mt-9">앞뒤 바꾸기</Button>
                    <DocumentPicker side="after" base={base} chosen={chosenItem(afterId)} excluded={beforeId} onChoose={(item) => chooseItem('after', item)} onClear={() => choose('after', null)} />
                </div>
            </Card>
            {error && <Notice kind="error">{error}</Notice>}
            {loading && <Loading>두 문서를 비교하는 중입니다.</Loading>}
            {comparison?.approximate && (
                <Notice kind="warning">PDF나 이미지는 문단과 글자를 다시 읽어 낸 것이라, 바뀌지 않은 곳이 섞이거나 바뀐 곳이 빠질 수 있습니다. 중요한 내용은 원본에서 확인하세요.</Notice>
            )}
            {unchecked.length > 0 && (
                <Notice kind="warning">
                    표를 제대로 읽지 못해 비교하지 않은 곳이 있습니다. 원본에서 확인하세요: {unchecked.map((item) => item.section || '(제목 없음)').join(', ')}
                </Notice>
            )}
            {comparison && (
                <Card padded={false} title={`바뀐 곳 ${comparison.total_changes}개`} description={comparison.total_changes > comparison.changes.length ? `앞의 ${comparison.changes.length}개만 보여 줍니다.` : undefined}>
                    {comparison.changes.length === 0
                        ? <EmptyState icon={<CheckIcon size={22} />} title="바뀐 곳을 찾지 못했습니다">띄어쓰기·문장부호·조 번호만 다른 곳은 보여 주지 않습니다.</EmptyState>
                        : <ChangeTable comparison={comparison} onOpen={setTarget} />}
                </Card>
            )}
        </div>
    );
}
