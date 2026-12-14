// 분석 결과 보기 부품: 문서 상태와 저장된 결과를 읽어 analysis/viewer.js 모듈에 넘긴다.
// 분석 결과 화면과 채팅의 오른쪽 서랍이 함께 쓴다. initialPage가 있으면 그 쪽을 먼저 연다.
// focusRefs(채팅 인용의 문서 참조)가 있으면 그 항목을 강조하고 보이게 스크롤한다. answerText(그 출처를 단
// 답변 줄)가 있으면 인용한 표 칸 중 답변의 숫자·글자와 같은 값의 칸을 따로 진하게 표시한다.
import {useEffect, useRef, useState} from 'react';

import {explain, getJson, request} from '../api';
import {mountViewer} from '../analysis/viewer';
import '../analysis/viewer.css';
import type {DocumentStatus} from '../types';
import {Loading, Notice} from './ui';

// 문서 하나의 분석 결과를 그린다. 문서 상태를 읽으면 onInfo로 알린다.
export default function AnalysisView({base, documentId, initialPage, focusRefs, answerText = '', onInfo, compact = false}: {
    base: string;
    documentId: string;
    initialPage?: number;
    focusRefs?: string[];
    answerText?: string;
    onInfo?: (info: DocumentStatus) => void;
    compact?: boolean;
}) {
    const rootRef = useRef<HTMLDivElement>(null);
    const [loaded, setLoaded] = useState(false);
    const [error, setError] = useState('');
    // 부모가 매번 새 배열을 넘겨도 같은 참조면 다시 읽지 않도록 문자열 하나로 비교한다.
    const focusKey = (focusRefs ?? []).join('\n');

    useEffect(() => {
        const root = rootRef.current;
        if (!root) {
            return;
        }
        let current = true;
        setLoaded(false);
        setError('');
        const viewer = mountViewer(root, {apiBase: base, call: request, explainError: explain});

        // 문서 상태와 저장된 구조화 결과를 읽어 보기에 넘기고, 지정한 쪽으로 옮긴다.
        async function load() {
            try {
                const status = await getJson<DocumentStatus>(`${base}/documents/${documentId}`);
                if (!current) {
                    return;
                }
                onInfo?.(status);
                const payload = await getJson<unknown>(`${base}/documents/${documentId}/result`);
                if (!current) {
                    return;
                }
                viewer.showPreview({id: status.id, filename: status.filename, status: status.status}, payload, initialPage);
                if (focusKey) {
                    viewer.focusReferences(focusKey.split('\n'), answerText);
                }
                setLoaded(true);
            } catch (failure) {
                if (current) {
                    setError(explain(failure));
                }
            }
        }

        load();
        return () => {
            current = false;
            viewer.clearPreview();
        };
        // onInfo는 부모가 매번 새로 만들 수 있어 다시 읽는 기준에서 뺀다.
    }, [base, documentId, initialPage, focusKey, answerText]);

    return (
        <div className="space-y-4">
            <Notice kind="error">{error}</Notice>
            {!error && !loaded && <Loading>분석 결과를 불러오는 중입니다.</Loading>}
            <div ref={rootRef} className={`analysis-viewer ${compact ? 'analysis-compact' : ''}`}>
                <section id="preview" hidden aria-labelledby="preview-title" className="space-y-4">
                    <div className="rounded-lg bg-white p-5 shadow-card">
                        <div className="flex flex-wrap items-start justify-between gap-3">
                            <div className="min-w-0">
                                <h2 id="preview-title" className="text-lg font-semibold break-all text-slate-900">분석 결과</h2>
                                <p id="parser-info" className="mt-0.5 text-xs text-slate-400"></p>
                            </div>
                            <p id="accuracy-summary" className="rounded-full bg-emerald-50 px-3 py-1 text-sm font-medium text-emerald-700 ring-1 ring-emerald-200 ring-inset"></p>
                        </div>
                        <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-slate-100 pt-4">
                            <div className="flex items-center gap-2">
                                <label className="flex items-center gap-2">
                                    페이지 <select id="page-select" aria-label="추출 페이지"></select>
                                </label>
                                <button id="page-prev" type="button" aria-label="이전 페이지" title="이전 페이지">‹ 이전</button>
                                <button id="page-next" type="button" aria-label="다음 페이지" title="다음 페이지">다음 ›</button>
                            </div>
                            <label className="flex items-center gap-2" htmlFor="preview-mode">원본 위 표시</label>
                            <select id="preview-mode" aria-label="원본 위 표시" defaultValue="selected">
                                <option value="selected">선택된 텍스트 줄</option>
                                <option value="original">원래 OCR·텍스트 줄</option>
                                <option value="layout">문서 레이아웃</option>
                                <option value="table">표·셀 구조</option>
                                <option value="image">원본만</option>
                            </select>
                            <button id="preview-retry" type="button">페이지 다시 불러오기</button>
                        </div>
                        <p id="preview-status" role="status" aria-live="polite" className="mt-2 text-xs text-slate-500"></p>
                        <p id="preview-mode-description" role="status" className="text-xs text-slate-400"></p>
                        <p id="answer-value-note" hidden className="mt-1 text-xs text-red-700">
                            빨간 칸: 답변에 나온 숫자·글자와 같은 값입니다. 답변이 이 칸을 썼다는 추정이며, 같은 값이 여러 칸에 있으면 모두 표시합니다.
                        </p>
                    </div>
                    <div className="viewer">
                        <section className="image-pane" aria-label="원본 페이지 보기">
                            <div className="pane-toolbar">
                                <h3>원본</h3>
                                <label>
                                    확대{' '}
                                    <select id="preview-zoom" aria-label="원본 이미지 확대" defaultValue="100">
                                        <option value="100">너비 맞춤</option>
                                        <option value="125">125%</option>
                                        <option value="150">150%</option>
                                        <option value="200">200%</option>
                                    </select>
                                </label>
                            </div>
                            <div id="image-viewport" className="image-viewport" tabIndex={0} aria-label="원본 이미지 스크롤">
                                <div id="page-image" className="page-image" hidden>
                                    <img id="page-raster" alt="선택한 원본 페이지" />
                                    <svg id="source-overlay" aria-label="추출 출처 영역"></svg>
                                </div>
                            </div>
                        </section>
                        <section className="items-pane" aria-label="추출 본문">
                            <div className="pane-toolbar">
                                <h3>추출 본문</h3>
                                <label>
                                    보기{' '}
                                    <select id="reading-mode" aria-label="추출 본문 보기" defaultValue="lines">
                                        <option value="lines">줄</option>
                                        <option value="paragraphs">문단</option>
                                        <option value="structure">문서 구조</option>
                                    </select>
                                </label>
                            </div>
                            <p id="reading-description" className="reading-description"></p>
                            <div id="reading-content" tabIndex={0} aria-label="읽기 순서의 추출 본문"></div>
                            <details id="diagnostics">
                                <summary>인식 항목별 OCR 신뢰도</summary>
                                <div id="extracted-items" tabIndex={0} aria-label="선택한 페이지의 인식 항목"></div>
                            </details>
                        </section>
                    </div>
                    {!compact && (
                        <details className="rounded-lg bg-white px-5 py-3 shadow-card">
                            <summary className="text-sm font-medium text-slate-600">구조화 JSON</summary>
                            <pre id="result" className="mt-3 max-h-96 overflow-auto rounded-lg bg-slate-950 p-4 text-xs break-all whitespace-pre-wrap text-slate-200"></pre>
                        </details>
                    )}
                    {compact && <pre id="result" hidden></pre>}
                </section>
            </div>
        </div>
    );
}
