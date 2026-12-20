// 파일 화면: 끌어다 놓기·선택 업로드(구성원 이상, 한 번에 여러 파일), 처리 상태 자동 조회, 원본 받기, 분석 결과 열기,
// 취소·다시 처리(구성원 이상), 삭제·복원(관리자). 파일 이름·오류 코드는 텍스트로만 표시한다.
// 지금 쪽에서 파일을 골라 두 파일을 비교하거나, 관리자는 여러 파일을 한 번에 삭제할 수 있다(한 파일씩 차례로 요청한다).
// 구성원 이상은 고른 파일에 태그를 붙일 수 있고, 태그를 누르면 그 태그가 붙은 파일만 본다.
// 목록은 서버에서 20개씩 쪽을 나눠 읽고, 파일 이름 검색·상태·태그 거르기도 서버가 한다.
// 위쪽 숫자 칸은 검색·거르기와 상관없는 프로젝트 전체 상태별 수(counts)다.
import {type DragEvent, useCallback, useEffect, useRef, useState} from 'react';
import {Link} from 'react-router';

import {explain, explainCode, getJson, request, sendJson} from '../api';
import {ConfirmDialog} from '../components/overlay';
import TagDialog from '../components/TagDialog';
import {useToast} from '../components/toast';
import {CloseIcon, CompareIcon, DownloadIcon, FileIcon, RefreshIcon, SearchIcon, TagIcon, TrashIcon, UploadIcon} from '../components/icons';
import {Button, Card, EmptyState, Loading, Notice, Pagination, StatusBadge, Td, Th, compactSelectClass, formatBytes, formatTime, linkButtonClass, useDebounced} from '../components/ui';
import type {ArchiveAccepted, DocumentPage, DocumentStatus, UploadAccepted} from '../types';
import {projectApi, useProject} from './ProjectLayout';

// 서버 값을 받기 전 기본값(시스템 설정의 업로드 최대 크기 기본 5MB). 목록을 읽으면 서버 값으로 바뀐다.
const DEFAULT_UPLOAD_BYTES = 5 * 1024 * 1024;
// 서버 값을 받기 전 기본값(시스템 설정의 PDF 최대 쪽수 기본 50쪽).
const DEFAULT_PDF_PAGES = 50;
// 고를 수 있는 파일 확장자. 실제 형식은 서버가 내용으로 확인한다.
const ACCEPTED_EXTENSIONS = '.pdf,.png,.jpg,.jpeg,.doc,.docx,.ppt,.pptx,.xls,.xlsx,.hwp,.hwpx,.txt,.md,.markdown,.csv,.html,.htm,.zip';
// 한 번에 고를 수 있는 파일 수. 업로드는 화면에서 한 파일씩 차례로 보낸다(서버 API는 요청마다 한 파일).
const MAX_FILES_PER_UPLOAD = 20;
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
    doc: 'text-blue-600',
    docx: 'text-blue-600',
    hwp: 'text-sky-600',
    hwpx: 'text-sky-600',
    ppt: 'text-orange-600',
    pptx: 'text-orange-600',
    xls: 'text-emerald-600',
    xlsx: 'text-emerald-600',
    csv: 'text-emerald-600',
    png: 'text-slate-500',
    jpg: 'text-slate-500',
    jpeg: 'text-slate-500',
};
// 업로드할 파일 한 개와 그 진행 상태. key는 멱등성 키로도 쓴다(실패해 다시 보내도 같은 키라 중복 등록되지 않는다).
interface QueuedFile {
    key: string;
    file: File;
    state: 'waiting' | 'uploading' | 'failed';
    message: string | null;
}

// 업로드 결과 요약(한 번 누른 업로드 동안 센다).
interface UploadSummary {
    uploaded: number;
    duplicates: number;
    failures: {filename: string; message: string}[];
}

// 분석 중인 PDF의 진행 글: 쪽마다 글자 인식이 끝나면 "3/12쪽", 모든 쪽이 끝나면 표·구조를 정리하는
// 마지막 단계라 "마무리 중". 쪽수를 모르면(DOCX 등·쪽수 세기 전) null.
function pageProgressLabel(item: DocumentStatus): string | null {
    const total = item.parse_pages_total;
    const done = item.parse_pages_done;
    if (item.status !== 'running' || total === null || done === null) {
        return null;
    }
    if (done >= total) {
        return `${total}쪽 읽음 · 마무리 중`;
    }
    return `${done}/${total}쪽`;
}

// 화면에서 보내기 전에 막은 업로드(크기 초과). 메시지는 화면에 그대로 보인다.
class UploadRejected extends Error {}

// 업로드 실패를 목록에 보일 안내 문구로 바꾼다. 서버·네트워크 오류는 공통 오류 안내를 쓴다.
function uploadFailureMessage(failure: unknown): string {
    if (failure instanceof UploadRejected) {
        return failure.message;
    }
    return explain(failure);
}

// 업로드 목록 한 줄의 상태 글: 실패면 이유, 아니면 크기와 대기·업로드 중.
function queuedFileStatus(item: QueuedFile): string {
    if (item.state === 'failed') {
        return item.message ?? '올리지 못했습니다.';
    }
    const progress = item.state === 'uploading' ? '업로드 중' : '대기';
    return `${formatBytes(item.file.size)} · ${progress}`;
}

// 행 오른쪽 아이콘 버튼(원본·다시 처리·삭제). 이름은 aria-label·title로 준다.
const ROW_ICON_BUTTON = 'inline-flex h-7 w-7 cursor-pointer items-center justify-center rounded-md text-slate-500 transition hover:bg-slate-100 hover:text-slate-900';

// 고른 파일로 비교 화면 주소를 만든다. 먼저 올린 파일을 이전 문서로 놓고, 읽을 수 있는 파일만 최대 두 개 넣는다.
function comparePathOf(items: DocumentStatus[]): string {
    const readable = items
        .filter((item) => READABLE_STATES.has(item.status))
        .sort((first, second) => first.created_at.localeCompare(second.created_at))
        .slice(0, 2);
    const params = new URLSearchParams();
    if (readable[0]) {
        params.set('before', readable[0].id);
    }
    if (readable[1]) {
        params.set('after', readable[1].id);
    }
    return `compare?${params}`;
}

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
    const [tagFilter, setTagFilter] = useState('');
    // 태그 대화상자에 올린 파일들(비어 있으면 닫힘).
    const [tagging, setTagging] = useState<DocumentStatus[]>([]);
    const searchText = useDebounced(query.trim());
    const [notice, setNotice] = useState<{kind: 'info' | 'error' | 'warning' | 'success'; text: string} | null>(null);
    const [queue, setQueue] = useState<QueuedFile[]>([]);
    const [uploading, setUploading] = useState(false);
    const [dragging, setDragging] = useState(false);
    const fileInput = useRef<HTMLInputElement>(null);
    const polls = useRef(0);
    // 삭제 확인 대화상자에 올린 파일들(비어 있으면 닫힘). 한 파일 삭제와 여러 파일 삭제가 같이 쓴다.
    const [removing, setRemoving] = useState<DocumentStatus[]>([]);
    const [removeSearchData, setRemoveSearchData] = useState(false);
    const [deleting, setDeleting] = useState(false);
    // 지금 쪽에서 고른 파일 ID. 쪽·보기·검색어·거르기가 바뀌면 비운다.
    const [selected, setSelected] = useState<Set<string>>(new Set());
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
        if (tagFilter) {
            params.set('tag', tagFilter);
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
    }, [base, showDeleted, offset, searchText, stateFilter, tagFilter]);

    useEffect(() => {
        polls.current = 0;
        load();
    }, [load]);

    // 삭제 보기·검색어·상태 거르기가 바뀌면 첫 쪽부터 본다.
    useEffect(() => {
        setOffset(0);
    }, [showDeleted, searchText, stateFilter, tagFilter]);

    // 다른 쪽·보기로 옮기면 고른 파일을 비운다(보이지 않는 파일이 함께 삭제되지 않게).
    useEffect(() => {
        setSelected(new Set());
    }, [showDeleted, searchText, stateFilter, tagFilter, offset]);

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

    // 고른 파일을 업로드 목록 뒤에 붙인다. 이미 목록에 있는 파일(이름·크기·수정 시각이 같음)은 건너뛰고,
    // 한 번에 고를 수 있는 수를 넘는 파일은 빼고 알린다. 같은 파일을 다시 고를 수 있게 선택 칸을 비운다.
    function addFiles(chosen: FileList | null) {
        const files = Array.from(chosen ?? []);
        if (fileInput.current) {
            fileInput.current.value = '';
        }
        if (files.length === 0) {
            return;
        }

        const known = new Set(queue.map((item) => `${item.file.name}/${item.file.size}/${item.file.lastModified}`));
        const fresh = files.filter((file) => !known.has(`${file.name}/${file.size}/${file.lastModified}`));
        const room = Math.max(0, MAX_FILES_PER_UPLOAD - queue.length);
        const accepted = fresh.slice(0, room);

        if (fresh.length > room) {
            setNotice({kind: 'warning', text: `한 번에 ${MAX_FILES_PER_UPLOAD}개까지 올릴 수 있습니다. ${fresh.length - room}개는 목록에 넣지 않았습니다.`});
        }
        setQueue((current) => [
            ...current,
            ...accepted.map((file): QueuedFile => ({key: crypto.randomUUID(), file, state: 'waiting', message: null})),
        ]);
    }

    // 업로드 목록에서 파일 한 개를 뺀다(업로드 중에는 버튼이 없다).
    function removeQueued(key: string) {
        setQueue((current) => current.filter((item) => item.key !== key));
    }

    // 업로드 목록의 파일 한 개 상태를 바꾼다.
    function updateQueued(key: string, state: QueuedFile['state'], message: string | null) {
        setQueue((current) => current.map((item) => (item.key === key ? {...item, state, message} : item)));
    }

    // 끌어다 놓은 파일을 모두 목록에 넣는다.
    function drop(event: DragEvent<HTMLLabelElement>) {
        event.preventDefault();
        setDragging(false);
        addFiles(event.dataTransfer.files);
    }

    // 끌고 있는 동안 놓을 자리를 강조한다.
    function dragOver(event: DragEvent<HTMLLabelElement>) {
        event.preventDefault();
        setDragging(true);
    }

    // 파일 한 개를 올린다. 크기가 넘으면 보내지 않는다. ZIP은 서버가 풀어 안의 파일마다 문서로 등록한다.
    // 성공하면 등록한 문서 수·같은 내용 파일 수와 ZIP 안에서 건너뛴 파일을 돌려주고, 실패하면 오류를 던진다.
    async function sendFile(item: QueuedFile): Promise<UploadSummary> {
        if (item.file.size > maxUploadBytes) {
            throw new UploadRejected(`파일 크기는 ${formatMegabytes(maxUploadBytes)} 이하여야 합니다. (UPLOAD_SIZE_LIMIT)`);
        }

        const isArchive = extensionOf(item.file.name) === 'zip';
        const path = isArchive ? 'documents/archive' : `documents?filename=${encodeURIComponent(item.file.name)}`;
        const response = await request(`${base}/${path}`, {
            method: 'POST',
            body: item.file,
            headers: {
                'Idempotency-Key': item.key,
                'Content-Type': 'application/octet-stream',
            },
        });
        const accepted: ArchiveAccepted = isArchive
            ? ((await response.json()) as ArchiveAccepted)
            : {documents: [(await response.json()) as UploadAccepted], skipped: []};

        return {
            uploaded: accepted.documents.length,
            duplicates: accepted.documents.filter((document) => document.same_file_document_ids.length > 0).length,
            failures: accepted.skipped.map((file) => ({filename: file.filename, message: explainCode(file.error_code)})),
        };
    }

    // 목록의 파일을 차례로 올린다. 올린 파일은 목록에서 빼고, 실패한 파일은 이유와 함께 남겨 다시 올릴 수 있다.
    // 끝나면 결과를 요약해 알리고 문서 목록을 첫 쪽부터 다시 읽는다.
    async function upload() {
        const pendingFiles = queue.filter((item) => item.state !== 'uploading');
        if (pendingFiles.length === 0) {
            return;
        }

        setUploading(true);
        setNotice(null);
        const summary: UploadSummary = {uploaded: 0, duplicates: 0, failures: []};

        for (const item of pendingFiles) {
            updateQueued(item.key, 'uploading', null);
            try {
                const sent = await sendFile(item);
                summary.uploaded += sent.uploaded;
                summary.duplicates += sent.duplicates;
                summary.failures.push(...sent.failures);
                removeQueued(item.key);
            } catch (failure) {
                const message = uploadFailureMessage(failure);
                summary.failures.push({filename: item.file.name, message});
                updateQueued(item.key, 'failed', message);
            }
        }

        setUploading(false);
        reportUpload(summary);
        polls.current = 0;
        if (offset === 0) {
            await load();
        } else {
            setOffset(0);
        }
    }

    // 업로드 결과를 알린다: 모두 성공이면 알림, 같은 내용 파일·실패가 있으면 화면 안내로 남긴다.
    // 실패한 파일은 이름과 이유를 안내에 함께 적는다(목록에도 남는다). ZIP 안에서 건너뛴 파일은 안내에만 적는다.
    function reportUpload(summary: UploadSummary) {
        const parts: string[] = [];
        if (summary.uploaded > 0) {
            parts.push(`${summary.uploaded}개를 업로드했습니다.`);
        }
        if (summary.duplicates > 0) {
            parts.push(`그중 ${summary.duplicates}개는 같은 내용의 파일이 이미 있습니다.`);
        }

        if (summary.failures.length > 0) {
            const reasons = summary.failures.map((failure) => `${failure.filename}: ${failure.message}`);
            parts.push(`${summary.failures.length}개는 올리지 못했습니다. ${reasons.join(' / ')}`);
            setNotice({kind: 'error', text: parts.join(' ')});
        } else if (summary.duplicates > 0) {
            setNotice({kind: 'warning', text: parts.join(' ')});
        } else {
            toast('success', `${parts.join(' ')} 분석이 끝나면 완료로 바뀝니다.`);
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

    // 확인 대화상자에 올린 파일을 차례로 삭제한다. 검색 데이터 삭제 여부는 대화상자의 선택을 따른다.
    // 실패한 파일이 있어도 나머지는 계속 삭제하고, 끝나면 삭제 수와 실패한 파일 이름·이유를 알린다.
    async function remove() {
        const items = removing;
        if (items.length === 0) {
            return;
        }
        setDeleting(true);
        const failures: string[] = [];
        let deleted = 0;
        for (const item of items) {
            try {
                await sendJson('DELETE', `${base}/documents/${item.id}?remove_search_data=${removeSearchData}`);
                deleted += 1;
            } catch (failure) {
                failures.push(`${item.filename}: ${explain(failure)}`);
            }
        }
        setDeleting(false);
        setRemoving([]);
        setSelected(new Set());
        reportRemoved(items, deleted, failures);
        polls.current = 0;
        await load();
    }

    // 삭제 결과를 알린다. 한 파일이면 이름으로, 여러 파일이면 수로 알리고 실패는 목록 위 안내로 남긴다.
    function reportRemoved(items: DocumentStatus[], deleted: number, failures: string[]) {
        if (failures.length === 0) {
            setNotice(null);
            toast('success', items.length === 1 ? `'${items[0].filename}'을(를) 삭제했습니다.` : `파일 ${deleted}개를 삭제했습니다.`);
            return;
        }
        const summary = deleted > 0 ? `파일 ${deleted}개를 삭제했고 ${failures.length}개는 삭제하지 못했습니다.` : '파일을 삭제하지 못했습니다.';
        setNotice({kind: 'error', text: `${summary} ${failures.join(' / ')}`});
    }

    // 태그를 저장했으면 대화상자를 닫고 목록을 다시 읽는다.
    function finishTagging(saved: number) {
        setTagging([]);
        setSelected(new Set());
        toast('success', saved === 1 ? '태그를 저장했습니다.' : `파일 ${saved}개에 태그를 붙였습니다.`);
        load();
    }

    // 삭제 확인 대화상자를 연다. 검색 데이터 삭제는 기본으로 끈다.
    function askRemove(items: DocumentStatus[]) {
        setRemoveSearchData(false);
        setRemoving(items);
    }

    // 파일 하나의 선택을 켜거나 끈다.
    function toggleSelected(id: string) {
        setSelected((previous) => {
            const next = new Set(previous);
            if (next.has(id)) {
                next.delete(id);
            } else {
                next.add(id);
            }
            return next;
        });
    }

    // 지금 쪽의 파일을 모두 고르거나 모두 푼다.
    function toggleAllSelected() {
        const ids = documents?.map((item) => item.id) ?? [];
        const allSelected = ids.length > 0 && ids.every((id) => selected.has(id));
        setSelected(allSelected ? new Set() : new Set(ids));
    }

    const counts = page?.counts;
    const filtering = searchText !== '' || stateFilter !== '' || tagFilter !== '';
    // 파일 고르기는 비교와 관리자의 여러 파일 삭제에 쓴다. 삭제한 파일 보기에서는 쓰지 않는다.
    const selectable = !showDeleted;
    const selectedItems = documents?.filter((item) => selected.has(item.id)) ?? [];
    const comparePath = comparePathOf(selectedItems);
    const allSelected = documents !== null && documents.length > 0 && selectedItems.length === documents.length;
    const removeDescription = removing.length === 1
        ? `'${removing[0].filename}'이(가) 목록과 검색·채팅에서 빠집니다. 원본과 분석 결과는 보존되어 관리자가 복원할 수 있습니다.`
        : `고른 파일 ${removing.length}개가 목록과 검색·채팅에서 빠집니다. 원본과 분석 결과는 보존되어 관리자가 복원할 수 있습니다.`;

    return (
        <div className="space-y-5">
            <ConfirmDialog
                open={removing.length > 0}
                title={removing.length > 1 ? `파일 ${removing.length}개를 삭제할까요?` : '파일을 삭제할까요?'}
                description={removeDescription}
                confirmLabel={deleting ? '삭제하는 중…' : '삭제'}
                danger
                busy={deleting}
                onConfirm={remove}
                onClose={() => setRemoving([])}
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
            {tagging.length > 0 && <TagDialog base={base} documents={tagging} onClose={() => setTagging([])} onSaved={finishTagging} />}
            {!showDeleted && counts && counts.total > 0 && (
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    <Stat label="전체 파일" value={counts.total} />
                    <Stat label="분석 완료" value={counts.done} tone="bg-emerald-500" />
                    <Stat label="분석 중" value={counts.processing} tone="bg-brand-500" />
                    <Stat label="실패·취소" value={counts.problem} tone="bg-red-500" />
                </div>
            )}
            {canUpload && (
                <Card title="파일 업로드" description={`PDF·이미지·한글·Word·PowerPoint·Excel·TXT·Markdown·CSV·HTML, 최대 ${formatMegabytes(maxUploadBytes)}(PDF는 ${maxPdfPages}쪽). ZIP은 풀어서 안의 파일을 하나씩 등록합니다. 스캔 문서와 문서 안 그림의 글자는 글자 인식(OCR)으로 읽습니다.`}>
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
                                <span className="block font-medium text-slate-800">파일을 여기에 끌어다 놓거나 눌러서 선택하세요</span>
                                <span className="block text-xs text-slate-500">한 번에 최대 {MAX_FILES_PER_UPLOAD}개 · 다시 누르면 목록에 더합니다</span>
                            </span>
                            <input
                                ref={fileInput}
                                id="document-file"
                                type="file"
                                multiple
                                accept={ACCEPTED_EXTENSIONS}
                                aria-label="올릴 원본 파일"
                                className="sr-only"
                                onChange={(event) => addFiles(event.target.files)}
                            />
                        </label>
                        <Button kind="primary" onClick={upload} disabled={queue.length === 0 || uploading} icon={<UploadIcon size={16} />} className="sm:h-auto sm:px-6">
                            업로드
                        </Button>
                    </div>
                    {queue.length > 0 && (
                        <ul aria-label="업로드할 파일" className="mt-3 divide-y divide-slate-100 rounded-lg border border-slate-200">
                            {queue.map((item) => (
                                <li key={item.key} className="flex items-center gap-3 px-3 py-2 text-sm">
                                    <FileBadge filename={item.file.name} />
                                    <span className="min-w-0 flex-1">
                                        <span className="block truncate font-medium text-slate-900">{item.file.name}</span>
                                        <span className={`block text-xs ${item.state === 'failed' ? 'text-red-600' : 'text-slate-500'}`}>
                                            {queuedFileStatus(item)}
                                        </span>
                                    </span>
                                    {!uploading && (
                                        <button type="button" aria-label={`${item.file.name} 빼기`} title="목록에서 빼기" className={ROW_ICON_BUTTON} onClick={() => removeQueued(item.key)}>
                                            <CloseIcon size={15} />
                                        </button>
                                    )}
                                </li>
                            ))}
                        </ul>
                    )}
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
                        {tagFilter && (
                            <button type="button" aria-label={`태그 ${tagFilter} 거르기 끄기`} onClick={() => setTagFilter('')} className="inline-flex cursor-pointer items-center gap-1 rounded-md bg-slate-900 px-2 py-1 text-[12.5px] text-white">
                                #{tagFilter}
                                <CloseIcon size={11} />
                            </button>
                        )}
                        <label className="flex cursor-pointer items-center gap-2 text-sm text-slate-600">
                            <input type="checkbox" className="h-4 w-4 cursor-pointer rounded accent-slate-900" checked={showDeleted} onChange={(event) => setShowDeleted(event.target.checked)} />
                            삭제한 파일 보기
                        </label>
                        <Button size="sm" icon={<RefreshIcon size={14} />} onClick={refreshList}>새로고침</Button>
                        {selectable && (
                            <Link to={comparePath} title="두 파일을 고르면 바로 비교합니다. 고르지 않으면 비교 화면에서 찾습니다." className={linkButtonClass('secondary', 'sm')}>
                                <CompareIcon size={14} />
                                비교
                            </Link>
                        )}
                        {selectable && canUpload && (
                            <Button size="sm" icon={<TagIcon size={14} />} disabled={selectedItems.length === 0} onClick={() => setTagging(selectedItems)}>
                                태그
                            </Button>
                        )}
                        {selectable && isAdmin && (
                            <Button size="sm" kind="danger" icon={<TrashIcon size={14} />} disabled={selectedItems.length === 0} onClick={() => askRemove(selectedItems)}>
                                {selectedItems.length > 0 ? `선택 삭제 (${selectedItems.length})` : '선택 삭제'}
                            </Button>
                        )}
                    </>
                }
            >
                {documents === null && <div className="px-5"><Loading>목록을 불러오는 중입니다.</Loading></div>}
                {documents?.length === 0 && filtering && (
                    <EmptyState icon={<SearchIcon size={22} weight="duotone" />} title="조건에 맞는 파일이 없습니다">
                        파일 이름·상태·태그 조건을 바꿔 보세요.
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
                                    {selectable && (
                                        <Th className="w-10">
                                            <input type="checkbox" aria-label="이 쪽의 파일 모두 고르기" className="h-4 w-4 cursor-pointer rounded accent-slate-900" checked={allSelected} onChange={toggleAllSelected} />
                                        </Th>
                                    )}
                                    <Th>파일</Th>
                                    <Th>상태</Th>
                                    <Th className="hidden md:table-cell">크기</Th>
                                    <Th className="hidden md:table-cell">업로드 시각</Th>
                                    <Th className="text-right">작업</Th>
                                </tr>
                            </thead>
                            <tbody>
                                {documents.map((item) => (
                                    <tr key={item.id} className={`transition-colors hover:bg-slate-50/70 ${selected.has(item.id) ? 'bg-slate-50' : ''}`}>
                                        {selectable && (
                                            <Td className="w-10">
                                                <input type="checkbox" aria-label={`${item.filename} 고르기`} className="h-4 w-4 cursor-pointer rounded accent-slate-900" checked={selected.has(item.id)} onChange={() => toggleSelected(item.id)} />
                                            </Td>
                                        )}
                                        <Td>
                                            <div className="flex min-w-0 items-center gap-3">
                                                <FileBadge filename={item.filename} />
                                                <div className="max-w-xs min-w-0">
                                                    <span className="font-medium break-all text-slate-900">{item.filename}</span>
                                                    {item.tags.length > 0 && (
                                                        <div className="mt-1 flex flex-wrap gap-1">
                                                            {item.tags.map((tag) => (
                                                                <button key={tag} type="button" title={`${tag} 태그가 붙은 파일만 보기`} onClick={() => setTagFilter(tag)} className="cursor-pointer rounded bg-slate-100 px-1.5 py-0.5 text-[11.5px] text-slate-600 hover:bg-slate-200">
                                                                    #{tag}
                                                                </button>
                                                            ))}
                                                        </div>
                                                    )}
                                                </div>
                                            </div>
                                        </Td>
                                        <Td>
                                            <div className="flex flex-col items-start gap-1">
                                                <StatusBadge status={item.status} />
                                                {pageProgressLabel(item) && (
                                                    <span className="text-xs text-slate-500 tabular-nums">{pageProgressLabel(item)}</span>
                                                )}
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
                                                            <button type="button" aria-label="삭제" title="삭제" className={`${ROW_ICON_BUTTON} hover:bg-red-50 hover:text-red-600`} onClick={() => askRemove([item])}>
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
