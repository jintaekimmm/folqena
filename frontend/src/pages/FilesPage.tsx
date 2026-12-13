// 파일 화면: 끌어다 놓기·선택 업로드(구성원 이상), 처리 상태 자동 조회, 원본 받기, 분석 결과 열기,
// 취소·다시 처리(구성원 이상), 삭제·복원(관리자). 파일 이름·오류 코드는 텍스트로만 표시한다.
// 목록은 서버에서 20개씩 쪽을 나눠 읽고, 파일 이름 검색·상태 거르기도 서버가 한다.
// 위쪽 숫자 칸은 검색·거르기와 상관없는 프로젝트 전체 상태별 수(counts)다.
import {type DragEvent, useCallback, useEffect, useRef, useState} from 'react';
import {Link} from 'react-router';

import {explain, getJson, request, sendJson} from '../api';
import {ConfirmDialog} from '../components/overlay';
import {useToast} from '../components/toast';
import {DownloadIcon, FileIcon, RefreshIcon, SearchIcon, TrashIcon, UploadIcon} from '../components/icons';
import {Button, Card, EmptyState, Loading, Notice, Pagination, StatusBadge, Td, Th, compactSelectClass, formatBytes, formatTime, linkButtonClass, useDebounced} from '../components/ui';
import type {DocumentPage, DocumentStatus, UploadAccepted} from '../types';
import {projectApi, useProject} from './ProjectLayout';

// 서버 값을 받기 전 기본값(시스템 설정의 업로드 최대 크기 기본 5MB). 목록을 읽으면 서버 값으로 바뀐다.
const DEFAULT_UPLOAD_BYTES = 5 * 1024 * 1024;
// 서버 값을 받기 전 기본값(시스템 설정의 PDF 최대 쪽수 기본 50쪽).
const DEFAULT_PDF_PAGES = 50;
// 처리 중 문서가 있으면 처음 2분은 2초마다, 그 뒤로는 10초마다 다시 읽는다.
// 긴 문서는 분석에 수십 분 걸릴 수 있어(쪽수 비례 제한 시간) 조회를 멈추지 않고 간격만 늘린다.
const FAST_POLL_INTERVAL_MS = 2000;
const SLOW_POLL_INTERVAL_MS = 10000;
const FAST_POLLS = 60;
const PAGE_SIZE = 20;
const ACTIVE_STATES = new Set(['uploading', 'queued', 'running']);
const FINISHED_STATES = new Set(['succeeded', 'needs_review', 'failed', 'cancelled']);
const READABLE_STATES = new Set(['succeeded', 'needs_review']);
// 오류 코드는 실패·취소일 때만 보인다(완료 문서의 검토 코드 등은 보이지 않는다).
const PROBLEM_STATES = new Set(['failed', 'cancelled']);
// 형식 표시는 무채색 타일에 확장자만 작게 색을 입힌다.
const FILE_TONES: Record<string, string> = {
    pdf: 'text-red-600',
    docx: 'text-blue-600',
    pptx: 'text-orange-600',
    xlsx: 'text-emerald-600',
    png: 'text-slate-500',
    jpg: 'text-slate-500',
    jpeg: 'text-slate-500',
};
// 행 오른쪽 아이콘 버튼(원본·다시 처리·삭제). 이름은 aria-label·title로 준다.
const ROW_ICON_BUTTON = 'inline-flex h-7 w-7 cursor-pointer items-center justify-center rounded-md text-slate-500 transition hover:bg-slate-100 hover:text-slate-900';

// 업로드 한도를 "5MB"·"7.5MB"처럼 보여 준다(정수 MB면 소수점 없이).
function formatMegabytes(bytes: number): string {
    const megabytes = bytes / 1024 / 1024;
    return `${Number.isInteger(megabytes) ? megabytes : megabytes.toFixed(1)}MB`;
}

// 파일 확장자를 소문자로 읽는다.
function extensionOf(filename: string): string {
    const dot = filename.lastIndexOf('.');
    return dot >= 0 ? filename.slice(dot + 1).toLowerCase() : '';
}

// 확장자별 색을 입힌 파일 표시. 개요 화면도 쓴다.
export function FileBadge({filename}: {filename: string}) {
    const extension = extensionOf(filename);
    return (
        <span className="flex h-8 w-8 shrink-0 flex-col items-center justify-center gap-px rounded-md border border-slate-200 bg-white text-slate-400">
            <FileIcon size={13} />
            <span className={`text-[8.5px] leading-none font-bold uppercase ${FILE_TONES[extension] ?? 'text-slate-500'}`}>{extension.slice(0, 4)}</span>
        </span>
    );
}

// 요약 숫자 한 칸. 숫자는 무채색이고 이름 앞 점에만 상태 색을 쓴다.
function Stat({label, value, tone}: {label: string; value: number; tone?: string}) {
    return (
        <div className="rounded-lg border border-slate-200 bg-white px-4 py-3">
            <p className="flex items-center gap-1.5 text-[12.5px] font-medium text-slate-500">
                {tone && <span className={`h-1.5 w-1.5 rounded-full ${tone}`} />}
                {label}
            </p>
            <p className="mt-1.5 text-[24px] leading-none font-semibold tracking-tight text-slate-900 tabular-nums">{value}</p>
        </div>
    );
}

// 문서 목록과 업로드·관리 동작을 보여 준다.
export default function FilesPage() {
    const project = useProject();
    const base = projectApi(project);
    // 보관한 프로젝트는 열람만 된다(올리기·다시 처리·삭제·복원 버튼을 숨긴다).
    const archived = project.archived_at !== null;
    const canUpload = project.role !== 'viewer' && !archived;
    const isAdmin = project.role === 'admin' && !archived;

    const [page, setPage] = useState<DocumentPage | null>(null);
    const maxUploadBytes = page?.max_upload_bytes ?? DEFAULT_UPLOAD_BYTES;
    const maxPdfPages = page?.max_pdf_pages ?? DEFAULT_PDF_PAGES;
    const [showDeleted, setShowDeleted] = useState(false);
    const [offset, setOffset] = useState(0);
    const [query, setQuery] = useState('');
    const [stateFilter, setStateFilter] = useState<'' | 'done' | 'processing' | 'problem'>('');
    const searchText = useDebounced(query.trim());
    const [notice, setNotice] = useState<{kind: 'info' | 'error' | 'warning' | 'success'; text: string} | null>(null);
    const [file, setFile] = useState<File | null>(null);
    const [uploading, setUploading] = useState(false);
    const [dragging, setDragging] = useState(false);
    const idempotencyKey = useRef<string | null>(null);
    const fileInput = useRef<HTMLInputElement>(null);
    const polls = useRef(0);
    const [removing, setRemoving] = useState<DocumentStatus | null>(null);
    const [removeSearchData, setRemoveSearchData] = useState(false);
    const toast = useToast();

    const documents = page?.items ?? null;

    // 지금 쪽을 다시 읽는다. 처리 중 문서가 있으면 끝날 때까지 자동으로 다시 읽는다.
    // 지우기 등으로 지금 쪽이 비었으면 앞 쪽으로 옮긴다.
    const load = useCallback(async () => {
        const params = new URLSearchParams({deleted: String(showDeleted), offset: String(offset), limit: String(PAGE_SIZE)});
        if (searchText) {
            params.set('q', searchText);
        }
        if (stateFilter) {
            params.set('state', stateFilter);
        }
        try {
            const loaded = await getJson<DocumentPage>(`${base}/documents?${params}`);
            if (loaded.items.length === 0 && offset > 0) {
                setOffset(Math.max(0, offset - PAGE_SIZE));
                return;
            }
            setPage(loaded);
        } catch (failure) {
            setNotice({kind: 'error', text: explain(failure)});
        }
    }, [base, showDeleted, offset, searchText, stateFilter]);

    useEffect(() => {
        polls.current = 0;
        load();
    }, [load]);

    // 삭제 보기·검색어·상태 거르기가 바뀌면 첫 쪽부터 본다.
    useEffect(() => {
        setOffset(0);
    }, [showDeleted, searchText, stateFilter]);

    const hasActive = documents?.some((item) => ACTIVE_STATES.has(item.status)) ?? false;
    useEffect(() => {
        if (!hasActive) {
            return;
        }
        // 처리 중 문서의 상태를 잠시 뒤 다시 읽는다(오래 걸리면 간격을 늘린다).
        const delay = polls.current < FAST_POLLS ? FAST_POLL_INTERVAL_MS : SLOW_POLL_INTERVAL_MS;
        const timer = window.setTimeout(() => {
            polls.current += 1;
            load();
        }, delay);
        return () => window.clearTimeout(timer);
    }, [documents, hasActive, load]);

    // 파일을 고르면 새 멱등성 키를 만든다(같은 파일 재전송은 같은 키).
    function chooseFile(chosen: File | null) {
        setFile(chosen);
        idempotencyKey.current = chosen ? crypto.randomUUID() : null;
        if (!chosen && fileInput.current) {
            fileInput.current.value = '';
        }
    }

    // 끌어다 놓은 첫 파일을 고른다.
    function drop(event: DragEvent<HTMLLabelElement>) {
        event.preventDefault();
        setDragging(false);
        chooseFile(event.dataTransfer.files?.[0] ?? null);
    }

    // 끌고 있는 동안 놓을 자리를 강조한다.
    function dragOver(event: DragEvent<HTMLLabelElement>) {
        event.preventDefault();
        setDragging(true);
    }

    // 크기를 확인한 뒤 원본을 올린다. 같은 내용 파일이 이미 있으면 알려 준다.
    async function upload() {
        if (!file) {
            return;
        }
        if (file.size > maxUploadBytes) {
            setNotice({kind: 'error', text: `파일 크기는 ${formatMegabytes(maxUploadBytes)} 이하여야 합니다. (UPLOAD_SIZE_LIMIT)`});
            return;
        }
        setUploading(true);
        setNotice({kind: 'info', text: '원본을 업로드하는 중입니다.'});
        try {
            const response = await request(`${base}/documents?filename=${encodeURIComponent(file.name)}`, {
                method: 'POST',
                body: file,
                headers: {
                    'Idempotency-Key': idempotencyKey.current ?? crypto.randomUUID(),
                    'Content-Type': 'application/octet-stream',
                },
            });
            const accepted = (await response.json()) as UploadAccepted;
            const duplicate = accepted.same_file_document_ids.length > 0;
            if (duplicate) {
                setNotice({kind: 'warning', text: `같은 내용의 파일이 이미 ${accepted.same_file_document_ids.length}개 있습니다. 업로드는 받았습니다.`});
            } else {
                setNotice(null);
                toast('success', `'${accepted.filename}'을(를) 업로드했습니다. 분석이 끝나면 완료로 바뀝니다.`);
            }
            chooseFile(null);
            polls.current = 0;
            if (offset === 0) {
                await load();
            } else {
                setOffset(0);
            }
        } catch (failure) {
            setNotice({kind: 'error', text: explain(failure)});
        } finally {
            setUploading(false);
        }
    }

    // 상태를 바꾸는 요청을 보내고 결과를 알린 뒤 목록을 다시 읽는다.
    async function act(method: string, path: string, done: string) {
        try {
            await sendJson(method, path);
            setNotice(null);
            toast('success', done);
            polls.current = 0;
            await load();
        } catch (failure) {
            setNotice({kind: 'error', text: explain(failure)});
        }
    }

    // 사용자가 직접 새로고침하면 자동 조회 횟수를 다시 센다(다시 2초 간격부터).
    function refreshList() {
        polls.current = 0;
        load();
    }

    // 확인 대화상자에서 고른 문서를 삭제한다. 검색 데이터 삭제 여부는 대화상자의 선택을 따른다.
    function remove() {
        const item = removing;
        if (!item) {
            return;
        }
        setRemoving(null);
        act('DELETE', `${base}/documents/${item.id}?remove_search_data=${removeSearchData}`, `'${item.filename}'을(를) 삭제했습니다.`);
    }

    // 삭제 확인 대화상자를 연다. 검색 데이터 삭제는 기본으로 끈다.
    function askRemove(item: DocumentStatus) {
        setRemoveSearchData(false);
        setRemoving(item);
    }

    const counts = page?.counts;
    const filtering = searchText !== '' || stateFilter !== '';

    return (
        <div className="space-y-5">
            <ConfirmDialog
                open={removing !== null}
                title="파일을 삭제할까요?"
                description={`'${removing?.filename ?? ''}'이(가) 목록과 검색·채팅에서 빠집니다. 원본과 분석 결과는 보존되어 관리자가 복원할 수 있습니다.`}
                confirmLabel="삭제"
                danger
                onConfirm={remove}
                onClose={() => setRemoving(null)}
            >
                <label className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-slate-200 p-3 text-sm">
                    <input
                        type="checkbox"
                        className="mt-0.5 h-4 w-4 cursor-pointer accent-red-600"
                        checked={removeSearchData}
                        onChange={(event) => setRemoveSearchData(event.target.checked)}
                    />
                    <span>
                        <span className="block font-medium text-slate-800">검색 데이터도 삭제</span>
                        <span className="block text-slate-500">끄면 검색에서만 숨기고, 복원하면 바로 다시 검색됩니다. 켜면 복원할 때 다시 색인합니다.</span>
                    </span>
                </label>
            </ConfirmDialog>
            {!showDeleted && counts && counts.total > 0 && (
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    <Stat label="전체 파일" value={counts.total} />
                    <Stat label="분석 완료" value={counts.done} tone="bg-emerald-500" />
                    <Stat label="분석 중" value={counts.processing} tone="bg-brand-500" />
                    <Stat label="실패·취소" value={counts.problem} tone="bg-red-500" />
                </div>
            )}
            {canUpload && (
                <Card title="파일 업로드" description={`DOCX·PPTX·XLSX·PDF·PNG·JPEG, 최대 ${formatMegabytes(maxUploadBytes)}(PDF는 ${maxPdfPages}쪽). 스캔 문서는 글자 인식(OCR)으로 읽습니다. Word·PowerPoint·Excel 안의 그림 글자도 OCR로 읽습니다.`}>
                    <div className="flex flex-col gap-3 sm:flex-row sm:items-stretch">
                        <label
                            htmlFor="document-file"
                            onDrop={drop}
                            onDragOver={dragOver}
                            onDragLeave={() => setDragging(false)}
                            className={`flex flex-1 cursor-pointer items-center gap-4 rounded-lg border border-dashed px-5 py-4 transition-colors ${dragging ? 'border-slate-500 bg-slate-50' : 'border-slate-300 bg-slate-50/50 hover:border-slate-400 hover:bg-slate-50'}`}
                        >
                            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md border border-slate-200 bg-white text-slate-600">
                                <UploadIcon />
                            </span>
                            <span className="min-w-0">
                                {file ? (
                                    <>
                                        <span className="block truncate font-medium text-slate-900">{file.name}</span>
                                        <span className="block text-xs text-slate-500">{formatBytes(file.size)} · 다른 파일을 선택하려면 다시 누르세요</span>
                                    </>
                                ) : (
                                    <>
                                        <span className="block font-medium text-slate-800">파일을 여기에 끌어다 놓거나 눌러서 선택하세요</span>
                                        <span className="block text-xs text-slate-500">한 번에 한 파일</span>
                                    </>
                                )}
                            </span>
                            <input
                                ref={fileInput}
                                id="document-file"
                                type="file"
                                accept=".docx,.pptx,.xlsx,.pdf,.png,.jpg,.jpeg"
                                aria-label="올릴 원본 파일"
                                className="sr-only"
                                onChange={(event) => chooseFile(event.target.files?.[0] ?? null)}
                            />
                        </label>
                        <Button kind="primary" onClick={upload} disabled={!file || uploading} icon={<UploadIcon size={16} />} className="sm:h-auto sm:px-6">
                            업로드
                        </Button>
                    </div>
                </Card>
            )}
            {notice && <Notice kind={notice.kind}>{notice.text}</Notice>}
            <Card
                padded={false}
                title={showDeleted ? '삭제한 파일' : '파일 목록'}
                actions={
                    <>
                        <label className="relative">
                            <span className="sr-only">파일 이름 찾기</span>
                            <SearchIcon size={15} className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-slate-400" />
                            <input type="search" value={query} maxLength={100} onChange={(event) => setQuery(event.target.value)} placeholder="파일 이름" className={`${compactSelectClass} w-44 pl-8`} />
                        </label>
                        <select aria-label="상태 필터" value={stateFilter} onChange={(event) => setStateFilter(event.target.value as typeof stateFilter)} className={compactSelectClass}>
                            <option value="">모든 상태</option>
                            <option value="done">완료</option>
                            <option value="processing">처리 중</option>
                            <option value="problem">실패·취소</option>
                        </select>
                        <label className="flex cursor-pointer items-center gap-2 text-sm text-slate-600">
                            <input type="checkbox" className="h-4 w-4 cursor-pointer rounded accent-slate-900" checked={showDeleted} onChange={(event) => setShowDeleted(event.target.checked)} />
                            삭제한 파일 보기
                        </label>
                        <Button size="sm" icon={<RefreshIcon size={14} />} onClick={refreshList}>새로고침</Button>
                    </>
                }
            >
                {documents === null && <div className="px-5"><Loading>목록을 불러오는 중입니다.</Loading></div>}
                {documents?.length === 0 && filtering && (
                    <EmptyState icon={<SearchIcon size={22} weight="duotone" />} title="조건에 맞는 파일이 없습니다">
                        파일 이름이나 상태 필터를 바꿔 보세요.
                    </EmptyState>
                )}
                {documents?.length === 0 && !filtering && (
                    <EmptyState icon={<FileIcon size={22} weight="duotone" />} title={showDeleted ? '삭제한 파일이 없습니다' : '아직 업로드한 파일이 없습니다'}>
                        {!showDeleted && canUpload ? '위에서 첫 문서를 업로드하면 분석을 시작합니다.' : null}
                    </EmptyState>
                )}
                {documents && documents.length > 0 && (
                    <div className="overflow-x-auto">
                        <table className="w-full" id="documents">
                            <thead>
                                <tr>
                                    <Th>파일</Th>
                                    <Th>상태</Th>
                                    <Th className="hidden md:table-cell">크기</Th>
                                    <Th className="hidden md:table-cell">업로드 시각</Th>
                                    <Th className="text-right">작업</Th>
                                </tr>
                            </thead>
                            <tbody>
                                {documents.map((item) => (
                                    <tr key={item.id} className="transition-colors hover:bg-slate-50/70">
                                        <Td>
                                            <div className="flex min-w-0 items-center gap-3">
                                                <FileBadge filename={item.filename} />
                                                <span className="max-w-xs font-medium break-all text-slate-900">{item.filename}</span>
                                            </div>
                                        </Td>
                                        <Td>
                                            <div className="flex flex-col items-start gap-1">
                                                <StatusBadge status={item.status} />
                                                {item.error_code && PROBLEM_STATES.has(item.status) && (
                                                    <span className="text-xs text-red-600">{item.error_code}</span>
                                                )}
                                                {item.deleted_at && (
                                                    <span className="text-xs text-slate-500">
                                                        {item.search_data_removed ? '검색 데이터 삭제됨' : '검색 데이터 보존'}
                                                    </span>
                                                )}
                                            </div>
                                        </Td>
                                        <Td className="hidden whitespace-nowrap text-slate-500 tabular-nums md:table-cell">{formatBytes(item.size_bytes)}</Td>
                                        <Td className="hidden whitespace-nowrap text-slate-500 md:table-cell">{formatTime(item.created_at)}</Td>
                                        <Td>
                                            <div className="flex flex-wrap justify-end gap-1.5">
                                                {showDeleted ? (
                                                    isAdmin && (
                                                        <Button size="sm" icon={<RefreshIcon size={14} />} onClick={() => act('POST', `${base}/documents/${item.id}/restore`, '복원했습니다.')}>
                                                            복원
                                                        </Button>
                                                    )
                                                ) : (
                                                    <>
                                                        {READABLE_STATES.has(item.status) && (
                                                            <Link to={item.id} className={linkButtonClass('secondary', 'sm')}>
                                                                <SearchIcon size={14} />
                                                                분석 결과
                                                            </Link>
                                                        )}
                                                        <a href={`${base}/documents/${item.id}/original`} aria-label="원본" title="원본 다운로드" className={ROW_ICON_BUTTON}>
                                                            <DownloadIcon size={15} />
                                                        </a>
                                                        {canUpload && ACTIVE_STATES.has(item.status) && (
                                                            <Button size="sm" onClick={() => act('POST', `${base}/jobs/${item.job_id}/cancel`, '취소했습니다.')}>
                                                                취소
                                                            </Button>
                                                        )}
                                                        {canUpload && FINISHED_STATES.has(item.status) && (
                                                            <button type="button" aria-label="다시 처리" title="다시 처리" className={ROW_ICON_BUTTON} onClick={() => act('POST', `${base}/documents/${item.id}/reprocess`, '다시 분석합니다.')}>
                                                                <RefreshIcon size={15} />
                                                            </button>
                                                        )}
                                                        {isAdmin && (
                                                            <button type="button" aria-label="삭제" title="삭제" className={`${ROW_ICON_BUTTON} hover:bg-red-50 hover:text-red-600`} onClick={() => askRemove(item)}>
                                                                <TrashIcon size={15} />
                                                            </button>
                                                        )}
                                                    </>
                                                )}
                                            </div>
                                        </Td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                )}
                {page && <Pagination total={page.total} offset={page.offset} limit={page.limit} onChange={setOffset} />}
            </Card>
        </div>
    );
}
