// 화면 위에 뜨는 부품: 가운데 대화상자(Modal), 확인 대화상자(ConfirmDialog), 오른쪽 서랍(Drawer).
// Esc와 바깥 영역 누르기로 닫히고, 열린 동안 뒤 화면 스크롤을 막는다.
import {type ReactNode, useEffect, useId} from 'react';

import {CloseIcon} from './icons';
import {Button} from './ui';

// 열린 동안 Esc로 닫고 뒤 화면 스크롤을 막는다.
function useOverlay(open: boolean, onClose: () => void) {
    useEffect(() => {
        if (!open) {
            return;
        }
        // Esc 키를 닫기로 처리한다.
        function handleKey(event: KeyboardEvent) {
            if (event.key === 'Escape') {
                onClose();
            }
        }
        const previous = document.body.style.overflow;
        document.body.style.overflow = 'hidden';
        window.addEventListener('keydown', handleKey);
        return () => {
            document.body.style.overflow = previous;
            window.removeEventListener('keydown', handleKey);
        };
    }, [open, onClose]);
}

// 가운데 대화상자. footer에 동작 버튼을 둔다.
export function Modal({open, title, description, onClose, children, footer, size = 'md'}: {
    open: boolean;
    title: string;
    description?: ReactNode;
    onClose: () => void;
    children?: ReactNode;
    footer?: ReactNode;
    size?: 'md' | 'lg';
}) {
    const titleId = useId();
    useOverlay(open, onClose);
    if (!open) {
        return null;
    }
    const width = size === 'lg' ? 'max-w-2xl' : 'max-w-md';
    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <button type="button" aria-label="닫기" tabIndex={-1} className="absolute inset-0 cursor-default bg-slate-900/40 backdrop-blur-[2px]" onClick={onClose} />
            <div role="dialog" aria-modal="true" aria-labelledby={titleId} className={`animate-pop-in relative w-full ${width} rounded-lg bg-white shadow-2xl ring-1 ring-slate-900/10`}>
                <div className="px-6 pt-5">
                    <h2 id={titleId} className="text-base font-semibold text-slate-900">{title}</h2>
                    {description && <div className="mt-1.5 text-sm leading-relaxed text-slate-500">{description}</div>}
                </div>
                {children && <div className="px-6 pt-4">{children}</div>}
                <div className="mt-5 flex justify-end gap-2 rounded-b-xl border-t border-slate-100 bg-slate-50/70 px-6 py-3">
                    {footer ?? <Button onClick={onClose}>닫기</Button>}
                </div>
            </div>
        </div>
    );
}

// 되돌리기 어려운 동작을 확인하는 대화상자.
export function ConfirmDialog({open, title, description, confirmLabel, danger = false, busy = false, onConfirm, onClose, children}: {
    open: boolean;
    title: string;
    description?: ReactNode;
    confirmLabel: string;
    danger?: boolean;
    busy?: boolean;
    onConfirm: () => void;
    onClose: () => void;
    children?: ReactNode;
}) {
    return (
        <Modal
            open={open}
            title={title}
            description={description}
            onClose={onClose}
            footer={
                <>
                    <Button onClick={onClose} disabled={busy}>취소</Button>
                    <Button kind={danger ? 'dangerSolid' : 'primary'} onClick={onConfirm} disabled={busy}>
                        {confirmLabel}
                    </Button>
                </>
            }
        >
            {children}
        </Modal>
    );
}

// 오른쪽에서 열리는 서랍. 넓은 내용(분석 결과 등)을 지금 화면을 떠나지 않고 보여 준다.
export function Drawer({open, title, subtitle, actions, onClose, children}: {
    open: boolean;
    title: ReactNode;
    subtitle?: ReactNode;
    actions?: ReactNode;
    onClose: () => void;
    children: ReactNode;
}) {
    const titleId = useId();
    useOverlay(open, onClose);
    if (!open) {
        return null;
    }
    return (
        <div className="fixed inset-0 z-40">
            <button type="button" aria-label="패널 닫기" tabIndex={-1} className="absolute inset-0 cursor-default bg-slate-900/30" onClick={onClose} />
            <aside
                role="dialog"
                aria-modal="true"
                aria-labelledby={titleId}
                className="animate-slide-in absolute inset-y-0 right-0 flex w-full max-w-[min(72rem,94vw)] flex-col bg-slate-50 shadow-2xl ring-1 ring-slate-900/10"
            >
                <header className="flex items-start gap-3 border-b border-slate-200 bg-white px-5 py-4">
                    <div className="min-w-0 flex-1">
                        <h2 id={titleId} className="truncate text-base font-semibold text-slate-900">{title}</h2>
                        {subtitle && <div className="mt-0.5 text-sm text-slate-500">{subtitle}</div>}
                    </div>
                    {actions}
                    <button type="button" aria-label="패널 닫기" onClick={onClose} className="cursor-pointer rounded-lg p-1.5 text-slate-400 transition hover:bg-slate-100 hover:text-slate-700">
                        <CloseIcon />
                    </button>
                </header>
                <div className="min-h-0 flex-1 overflow-y-auto p-5">{children}</div>
            </aside>
        </div>
    );
}
