// 화면 오른쪽 위에 잠깐 떴다 사라지는 알림(성공·오류·안내). 오류는 조금 더 오래 보인다.
import {createContext, type ReactNode, useCallback, useContext, useMemo, useState} from 'react';

import {CloseIcon} from './icons';

type ToastKind = 'success' | 'error' | 'info';

interface ToastItem {
    id: number;
    kind: ToastKind;
    text: string;
}

const ToastContext = createContext<((kind: ToastKind, text: string) => void) | null>(null);

const TOAST_STYLES: Record<ToastKind, string> = {
    success: 'bg-emerald-500',
    error: 'bg-red-500',
    info: 'bg-brand-500',
};

// 알림 목록을 관리하고 화면에 그린다.
export function ToastProvider({children}: {children: ReactNode}) {
    const [items, setItems] = useState<ToastItem[]>([]);

    // 알림 하나를 지운다.
    const dismiss = useCallback((id: number) => {
        setItems((current) => current.filter((item) => item.id !== id));
    }, []);

    // 알림을 더하고 일정 시간 뒤 지운다(오류 7초, 나머지 4초).
    const show = useCallback(
        (kind: ToastKind, text: string) => {
            const id = Date.now() + Math.random();
            setItems((current) => [...current.slice(-3), {id, kind, text}]);
            window.setTimeout(() => dismiss(id), kind === 'error' ? 7000 : 4000);
        },
        [dismiss],
    );

    const value = useMemo(() => show, [show]);
    return (
        <ToastContext.Provider value={value}>
            {children}
            <div className="pointer-events-none fixed top-4 right-4 z-[60] flex w-[min(24rem,calc(100vw-2rem))] flex-col gap-2">
                {items.map((item) => (
                    <div
                        key={item.id}
                        role={item.kind === 'error' ? 'alert' : 'status'}
                        className="animate-pop-in pointer-events-auto flex items-start gap-3 rounded-lg bg-white px-4 py-3 text-sm text-slate-700 shadow-lg ring-1 ring-slate-900/10"
                    >
                        <span className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${TOAST_STYLES[item.kind]}`} />
                        <span className="flex-1">{item.text}</span>
                        <button type="button" aria-label="알림 닫기" onClick={() => dismiss(item.id)} className="cursor-pointer text-slate-400 hover:text-slate-600">
                            <CloseIcon size={14} />
                        </button>
                    </div>
                ))}
            </div>
        </ToastContext.Provider>
    );
}

// 알림을 띄우는 함수를 읽는다.
export function useToast(): (kind: ToastKind, text: string) => void {
    const show = useContext(ToastContext);
    if (!show) {
        throw new Error('TOAST_PROVIDER_MISSING');
    }
    return show;
}
