// 여러 화면이 함께 쓰는 UI 조각(버튼·카드·입력·상태 표시·빈 화면). Tailwind 클래스만 쓴다.
import {type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes, useEffect, useState} from 'react';

import {BackIcon, ChevronRightIcon} from './icons';

import type {DocumentState} from '../types';

type ButtonKind = 'primary' | 'secondary' | 'danger' | 'dangerSolid' | 'ghost';
type ButtonSize = 'sm' | 'md';

// 기본 버튼은 거의 검정 단색, 보조 버튼은 흰 바탕에 얇은 선이다(그라데이션·색 그림자 없음).
const BUTTON_STYLES: Record<ButtonKind, string> = {
    primary: 'bg-slate-900 text-white hover:bg-slate-800 active:bg-slate-950 disabled:bg-slate-300 disabled:text-white',
    secondary: 'bg-white text-slate-800 ring-1 ring-inset ring-slate-200 hover:bg-slate-50 disabled:text-slate-400',
    danger: 'bg-white text-red-600 ring-1 ring-inset ring-slate-200 hover:bg-red-50 hover:ring-red-200 disabled:text-red-300',
    dangerSolid: 'bg-red-600 text-white hover:bg-red-700 disabled:bg-red-300',
    ghost: 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 disabled:text-slate-300',
};

const BUTTON_SIZES: Record<ButtonSize, string> = {
    sm: 'h-7 px-2.5 text-[12.5px] gap-1.5',
    md: 'h-8.5 px-3.5 text-[13px] gap-2',
};

// 종류·크기별 색을 입힌 버튼. icon이 있으면 글자 앞에 붙인다.
export function Button({
    kind = 'secondary',
    size = 'md',
    icon,
    className = '',
    type = 'button',
    children,
    ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {kind?: ButtonKind; size?: ButtonSize; icon?: ReactNode}) {
    return (
        <button
            type={type}
            className={`inline-flex shrink-0 cursor-pointer items-center justify-center rounded-md font-medium transition-colors disabled:cursor-not-allowed ${BUTTON_SIZES[size]} ${BUTTON_STYLES[kind]} ${className}`}
            {...props}
        >
            {icon}
            {children}
        </button>
    );
}

// 버튼처럼 보이는 링크 스타일(react-router Link·a에 붙인다).
export function linkButtonClass(kind: ButtonKind = 'secondary', size: ButtonSize = 'md'): string {
    return `inline-flex shrink-0 cursor-pointer items-center justify-center rounded-md font-medium transition-colors ${BUTTON_SIZES[size]} ${BUTTON_STYLES[kind]}`;
}

// 흰 배경 영역. 제목·설명·오른쪽 동작을 위에 둔다.
export function Card({title, description, actions, children, className = '', padded = true}: {
    title?: ReactNode;
    description?: ReactNode;
    actions?: ReactNode;
    children: ReactNode;
    className?: string;
    padded?: boolean;
}) {
    return (
        <section className={`min-w-0 rounded-lg border border-slate-200 bg-white ${className}`}>
            {(title || actions) && (
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-5 py-3">
                    <div>
                        {title && <h2 className="text-[13.5px] font-semibold text-slate-900">{title}</h2>}
                        {description && <p className="mt-0.5 text-[12.5px] text-slate-500">{description}</p>}
                    </div>
                    {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
                </div>
            )}
            <div className={padded ? 'p-5' : ''}>{children}</div>
        </section>
    );
}

// 설정 한 줄: 왼쪽에 이름과 설명, 오른쪽에 그 설정의 입력. 좁은 화면에서는 위아래로 놓는다.
// control이 wide(기본)이면 설명 18rem·입력 나머지, narrow이면 설명이 나머지·입력 15rem(숫자칸·체크박스처럼 작은 입력).
export function SettingRow({title, description, children, control = 'wide'}: {
    title: string;
    description: ReactNode;
    children: ReactNode;
    control?: 'wide' | 'narrow';
}) {
    const columns = control === 'wide' ? 'md:grid-cols-[18rem_minmax(0,1fr)]' : 'md:grid-cols-[minmax(0,1fr)_15rem] md:gap-10';
    return (
        <div className={`grid gap-4 border-t border-slate-100 py-6 first:border-t-0 first:pt-0 ${columns}`}>
            <div className={control === 'narrow' ? 'max-w-2xl' : ''}>
                <p className="text-sm font-semibold text-slate-900">{title}</p>
                <div className="mt-1 text-sm leading-relaxed text-slate-500">{description}</div>
            </div>
            <div className="space-y-2.5">{children}</div>
        </div>
    );
}

// 화면 제목과 설명, 오른쪽 동작.
export function PageHeader({title, description, actions}: {
    title: ReactNode;
    description?: ReactNode;
    actions?: ReactNode;
}) {
    return (
        <div className="flex flex-wrap items-end justify-between gap-4 pb-2">
            <div>
                <h1 className="text-[22px] font-semibold tracking-[-0.025em] text-slate-950">{title}</h1>
                {description && <p className="mt-1 text-[13.5px] text-slate-500">{description}</p>}
            </div>
            {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
        </div>
    );
}

// 아이콘과 문구로 빈 상태를 보여 준다.
export function EmptyState({icon, title, children}: {icon?: ReactNode; title: string; children?: ReactNode}) {
    return (
        <div className="flex flex-col items-center justify-center px-6 py-14 text-center">
            {icon && (
                <div className="empty-rings mb-4 flex h-[120px] w-[120px] items-center justify-center">
                    <div className="flex h-11 w-11 items-center justify-center rounded-lg border border-slate-200 bg-white text-slate-500">{icon}</div>
                </div>
            )}
            <p className="text-[14px] font-semibold text-slate-900">{title}</p>
            {children && <div className="mt-1 max-w-md text-sm text-slate-500">{children}</div>}
        </div>
    );
}

// 돌아가는 원(불러오는 중).
export function Spinner({className = ''}: {className?: string}) {
    return (
        <span
            aria-hidden="true"
            className={`inline-block h-4 w-4 animate-spin rounded-full border-2 border-current border-r-transparent ${className}`}
        />
    );
}

// 불러오는 중 안내.
export function Loading({children}: {children: ReactNode}) {
    return (
        <div role="status" className="flex items-center gap-2 px-1 py-6 text-sm text-slate-500">
            <Spinner className="text-slate-400" />
            {children}
        </div>
    );
}

// 입력칸: 얇은 선, 초점이면 선이 진해지고 바깥에 옅은 테두리가 생긴다.
const INPUT_CLASS =
    'block w-full rounded-md border-0 bg-white px-3 py-[7px] text-[13.5px] text-slate-900 ring-1 ring-inset ring-slate-200 transition-shadow placeholder:text-slate-400 focus:ring-slate-400 focus:shadow-[0_0_0_3px_rgb(9_9_11/.06)] focus:outline-none disabled:bg-slate-50 disabled:text-slate-500';

// 이름표가 붙은 입력칸.
export function TextField({label, hint, ...props}: InputHTMLAttributes<HTMLInputElement> & {
    label: string;
    hint?: string;
}) {
    return (
        <label className="block text-sm">
            <span className="mb-1.5 block text-[13px] font-medium text-slate-700">{label}</span>
            <input className={INPUT_CLASS} {...props} />
            {hint && <span className="mt-1 block text-xs text-slate-500">{hint}</span>}
        </label>
    );
}

// 이름표가 붙은 선택칸.
export function SelectField({label, children, ...props}: SelectHTMLAttributes<HTMLSelectElement> & {
    label: string;
}) {
    return (
        <label className="block text-sm">
            <span className="mb-1.5 block text-[13px] font-medium text-slate-700">{label}</span>
            <select className={`${INPUT_CLASS} cursor-pointer pr-8`} {...props}>
                {children}
            </select>
        </label>
    );
}

export const inputClass = INPUT_CLASS;

// 도구 막대처럼 내용 폭만 차지하는 선택칸(inputClass의 w-full 없이 같은 모양).
export const compactSelectClass =
    'block w-auto rounded-md border-0 bg-white py-[7px] pr-8 pl-3 text-[13.5px] text-slate-900 ring-1 ring-inset ring-slate-200 focus:ring-slate-400 focus:shadow-[0_0_0_3px_rgb(9_9_11/.06)] focus:outline-none';

type NoticeKind = 'info' | 'error' | 'success' | 'warning';

const NOTICE_STYLES: Record<NoticeKind, string> = {
    info: 'border-slate-200 bg-slate-50 text-slate-700',
    error: 'border-red-200 bg-red-50/60 text-red-700',
    success: 'border-emerald-200 bg-emerald-50/60 text-emerald-800',
    warning: 'border-amber-200 bg-amber-50/60 text-amber-800',
};

const NOTICE_DOTS: Record<NoticeKind, string> = {
    info: 'bg-slate-400',
    error: 'bg-red-500',
    success: 'bg-emerald-500',
    warning: 'bg-amber-500',
};

// 처리 상태·오류 안내 한 줄. 내용이 없으면 그리지 않는다.
export function Notice({kind = 'info', children}: {kind?: NoticeKind; children: ReactNode}) {
    if (!children) {
        return null;
    }
    const role = kind === 'error' ? 'alert' : 'status';
    return (
        <div role={role} aria-live="polite" className={`flex items-start gap-2.5 rounded-md border px-3.5 py-2.5 text-[13px] ${NOTICE_STYLES[kind]}`}>
            <span className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${NOTICE_DOTS[kind]}`} />
            <span>{children}</span>
        </div>
    );
}

// 처리 상태 표시 이름. 검토 필요는 처리는 끝났지만 원본과 대조할 사유(낮은 OCR 신뢰도 등)가 있는 문서다.
const STATUS_LABELS: Record<DocumentState, string> = {
    uploading: '업로드 중',
    queued: '대기 중',
    running: '분석 중',
    succeeded: '완료',
    needs_review: '검토 필요',
    failed: '실패',
    cancelled: '취소됨',
};

// 상태 표시는 글자를 무채색으로 두고 앞의 점·돌아가는 표시에만 색을 쓴다.
const STATUS_STYLES: Record<DocumentState, string> = {
    uploading: 'text-sky-600',
    queued: 'text-slate-400',
    running: 'text-brand-600',
    succeeded: 'text-emerald-500',
    needs_review: 'text-amber-500',
    failed: 'text-red-500',
    cancelled: 'text-slate-400',
};

const ACTIVE_STATES = new Set<DocumentState>(['uploading', 'queued', 'running']);

// 문서 처리 상태 표시. 처리 중이면 돌아가는 표시를 붙인다.
export function StatusBadge({status}: {status: DocumentState}) {
    return (
        <span className="inline-flex items-center gap-1.5 text-[12.5px] font-medium text-slate-700">
            <span className={`inline-flex ${STATUS_STYLES[status]}`}>
                {ACTIVE_STATES.has(status) ? <Spinner className="h-3 w-3 border-[1.5px]" /> : <span className="h-2 w-2 rounded-full bg-current" />}
            </span>
            {STATUS_LABELS[status]}
        </span>
    );
}

// 작은 이름표(역할·방식 등).
export function Tag({children, tone = 'slate'}: {children: ReactNode; tone?: 'slate' | 'blue' | 'violet' | 'green' | 'amber'}) {
    const tones = {
        slate: 'bg-slate-100 text-slate-700',
        blue: 'bg-brand-50 text-brand-700',
        violet: 'bg-violet-50 text-violet-700',
        green: 'bg-emerald-50 text-emerald-700',
        amber: 'bg-amber-50 text-amber-800',
    };
    return <span className={`inline-flex items-center rounded px-1.5 py-0.5 text-[11.5px] font-medium ${tones[tone]}`}>{children}</span>;
}

// 표의 머리 칸.
export function Th({children, className = ''}: {children?: ReactNode; className?: string}) {
    return <th className={`border-b border-slate-200 px-4 py-2 text-left text-[12px] font-medium text-slate-500 ${className}`}>{children}</th>;
}

// 표의 칸.
export function Td({children, className = ''}: {children?: ReactNode; className?: string}) {
    return <td className={`border-t border-slate-100 px-4 py-2.5 align-middle text-[13.5px] ${className}`}>{children}</td>;
}

// 사람 이름 앞 글자로 만든 둥근 표시(사용자). 프로젝트는 고른 아이콘을 쓰는 ProjectIcon을 쓴다.
// 같은 이름은 항상 같은 색이 되도록 글자 코드 합으로 색을 고른다.
export function Avatar({name, size = 'md'}: {name: string; size?: 'xs' | 'sm' | 'md' | 'lg'}) {
    // 사람 표시는 무채색 바탕에 글자 하나로 둔다(색은 상태 표시에만 쓴다). 명암만 이름마다 조금 다르다.
    const palette = [
        'bg-slate-200 text-slate-700',
        'bg-slate-100 text-slate-700 ring-1 ring-inset ring-slate-200',
        'bg-slate-800 text-white',
    ];
    const code = [...name].reduce((total, character) => total + character.charCodeAt(0), 0);
    const sizes = {xs: 'h-5 w-5 text-[10px]', sm: 'h-7 w-7 text-xs', md: 'h-9 w-9 text-sm', lg: 'h-11 w-11 text-base'};
    return (
        <span aria-hidden="true" className={`inline-flex shrink-0 items-center justify-center rounded-full font-semibold ${sizes[size]} ${palette[code % palette.length]}`}>
            {[...name.trim()][0]?.toUpperCase() ?? '?'}
        </span>
    );
}

export const ROLE_LABELS = {admin: '관리자', member: '구성원', viewer: '조회자'} as const;
export const MODE_LABELS = {rag: 'RAG', agentic: 'Agentic RAG'} as const;

// 시각 문자열을 한국어 날짜·시각으로 보여 준다.
export function formatTime(value: string): string {
    return new Date(value).toLocaleString('ko-KR', {dateStyle: 'short', timeStyle: 'short'});
}

// 시각 문자열을 한국어 날짜(연·월·일)로만 보여 준다.
export function formatDate(value: string): string {
    return new Date(value).toLocaleDateString('ko-KR', {year: 'numeric', month: '2-digit', day: '2-digit'});
}

// 바이트 수를 KB·MB로 보여 준다.
export function formatBytes(value: number): string {
    if (value >= 1024 * 1024) {
        return `${(value / 1024 / 1024).toFixed(1)} MB`;
    }
    return `${Math.max(1, Math.round(value / 1024))} KB`;
}

// 쪽 번호 목록을 만든다. 처음·끝·현재 앞뒤 한 쪽만 숫자로 두고 나머지는 'gap'(…)으로 줄인다.
function pageWindow(current: number, pages: number): (number | 'gap')[] {
    const wanted = new Set([1, pages, current - 1, current, current + 1]);
    const list: (number | 'gap')[] = [];
    for (let page = 1; page <= pages; page += 1) {
        if (wanted.has(page)) {
            list.push(page);
        } else if (list[list.length - 1] !== 'gap') {
            list.push('gap');
        }
    }
    return list;
}

// 목록 아래 쪽 넘김. "1–20 / 134" 범위와 이전·쪽 번호·다음 버튼을 보인다. 한 쪽뿐이면 범위만 보인다.
// onChange에는 새 offset을 넘긴다.
export function Pagination({total, offset, limit, onChange, unit = '개'}: {
    total: number;
    offset: number;
    limit: number;
    onChange: (offset: number) => void;
    unit?: string;
}) {
    if (total === 0) {
        return null;
    }

    const pages = Math.max(1, Math.ceil(total / limit));
    const current = Math.min(pages, Math.floor(offset / limit) + 1);
    const first = (current - 1) * limit + 1;
    const last = Math.min(total, current * limit);
    const base = 'inline-flex h-8 min-w-8 items-center justify-center rounded-md px-2 text-[13px] font-medium tabular-nums transition';

    return (
        <nav aria-label="페이지 이동" className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 px-5 py-2.5">
            <p className="text-[12.5px] text-slate-500 tabular-nums">
                {first.toLocaleString('ko-KR')}–{last.toLocaleString('ko-KR')} / {total.toLocaleString('ko-KR')}{unit}
            </p>
            {pages > 1 && (
                <div className="flex items-center gap-1">
                    <button type="button" aria-label="이전 페이지" disabled={current === 1} onClick={() => onChange((current - 2) * limit)} className={`${base} text-slate-600 hover:bg-slate-100 disabled:text-slate-300 disabled:hover:bg-transparent`}>
                        <BackIcon size={14} weight="bold" />
                    </button>
                    {pageWindow(current, pages).map((page, index) =>
                        page === 'gap' ? (
                            <span key={`gap-${index}`} className="px-1 text-[13px] text-slate-400">…</span>
                        ) : (
                            <button
                                key={page}
                                type="button"
                                aria-label={`${page}페이지`}
                                aria-current={page === current ? 'page' : undefined}
                                onClick={() => onChange((page - 1) * limit)}
                                className={`${base} ${page === current ? 'bg-slate-100 text-slate-950' : 'text-slate-600 hover:bg-slate-100'}`}
                            >
                                {page}
                            </button>
                        ),
                    )}
                    <button type="button" aria-label="다음 페이지" disabled={current === pages} onClick={() => onChange(current * limit)} className={`${base} text-slate-600 hover:bg-slate-100 disabled:text-slate-300 disabled:hover:bg-transparent`}>
                        <ChevronRightIcon size={14} weight="bold" />
                    </button>
                </div>
            )}
        </nav>
    );
}

// 화면에 다 읽은 목록에서 offset부터 limit개를 잘라 낸다(브라우저 쪽 쪽 나누기).
export function pageOf<Item>(items: Item[], offset: number, limit: number): Item[] {
    return items.slice(offset, offset + limit);
}

// 값이 delay밀리초 동안 바뀌지 않으면 그 값을 돌려준다(검색어 입력마다 서버를 부르지 않기 위해).
export function useDebounced<Value>(value: Value, delay = 300): Value {
    const [settled, setSettled] = useState(value);

    useEffect(() => {
        const timer = window.setTimeout(() => setSettled(value), delay);
        return () => window.clearTimeout(timer);
    }, [value, delay]);

    return settled;
}
