// 답변 평가: 좋음은 누르면 바로 저장하고, 나쁨은 이유와 의견을 적어 저장한다. 같은 평가를 다시 누르면 지운다.
// 대화는 만든 사람만 보지만 평가한 질문과 답은 프로젝트 관리자가 본다. 나쁨은 대화상자에서, 좋음은 저장 알림에서 알린다.
import {type FormEvent, useState} from 'react';

import {explain, sendJson} from '../api';
import type {Message, RatingReason} from '../types';
import {ThumbDownIcon, ThumbUpIcon} from './icons';
import {Modal} from './overlay';
import {useToast} from './toast';
import {Button, Notice, SelectField, inputClass} from './ui';

const MAX_COMMENT = 500;
export const RATING_REASONS: Record<RatingReason, string> = {
    wrong: '내용이 틀림',
    source: '출처가 맞지 않음',
    missing: '문서에 있는데 못 찾음',
    other: '기타',
};

// 평가 버튼 모양. 고른 평가는 진하게 보인다.
function buttonClass(chosen: boolean): string {
    return `inline-flex cursor-pointer items-center rounded-md p-1.5 transition hover:bg-slate-100 hover:text-slate-900 ${chosen ? 'bg-slate-100 text-slate-900' : 'text-slate-500'}`;
}

// 나쁨의 이유와 의견을 받는 대화상자.
function BadRatingDialog({message, onSave, onClose}: {message: Message; onSave: (reason: RatingReason | null, comment: string | null) => Promise<void>; onClose: () => void}) {
    const [reason, setReason] = useState<RatingReason | ''>(message.rating?.reason ?? '');
    const [comment, setComment] = useState(message.rating?.comment ?? '');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    // 평가를 저장한다. 실패하면 적은 내용을 남겨 두고 이유를 보인다.
    async function save(event: FormEvent) {
        event.preventDefault();
        setBusy(true);
        setError('');
        try {
            await onSave(reason || null, comment.trim() || null);
        } catch (failure) {
            setError(explain(failure));
            setBusy(false);
        }
    }

    return (
        <Modal
            open
            title="이 답변의 아쉬운 점"
            description="평가하면 이 질문과 답변을 프로젝트 관리자가 볼 수 있습니다."
            onClose={onClose}
            footer={
                <>
                    <Button onClick={onClose}>닫기</Button>
                    <Button kind="primary" type="submit" form="bad-rating" disabled={busy}>저장</Button>
                </>
            }
        >
            <form id="bad-rating" onSubmit={save} className="space-y-3">
                <Notice kind="error">{error}</Notice>
                <SelectField label="이유" value={reason} onChange={(event) => setReason(event.target.value as RatingReason | '')}>
                    <option value="">고르지 않음</option>
                    {Object.entries(RATING_REASONS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </SelectField>
                <label className="block text-sm">
                    <span className="mb-1.5 block text-[13px] font-medium text-slate-700">의견(선택)</span>
                    <textarea rows={3} maxLength={MAX_COMMENT} value={comment} onChange={(event) => setComment(event.target.value)} className={inputClass} />
                </label>
            </form>
        </Modal>
    );
}

// path는 이 메시지의 평가 API 경로다. 저장한 메시지를 onChange로 넘긴다.
export default function AnswerRating({message, path, onChange}: {message: Message; path: string; onChange: (message: Message) => void}) {
    const toast = useToast();
    const [writing, setWriting] = useState(false);
    const value = message.rating?.value ?? null;

    // 나쁨을 이유·의견과 함께 저장한다. 실패는 대화상자가 보인다.
    async function saveBad(reason: RatingReason | null, comment: string | null) {
        onChange(await sendJson<Message>('PUT', path, {value: 'bad', reason, comment}));
        setWriting(false);
        toast('success', '평가를 저장했습니다.');
    }

    // 좋음을 저장하거나, 이미 남긴 평가를 지운다.
    async function change(next: 'good' | null) {
        try {
            const saved = next ? await sendJson<Message>('PUT', path, {value: next}) : await sendJson<Message>('DELETE', path);
            onChange(saved);
            toast('success', next ? '평가를 저장했습니다. 이 질문과 답변을 프로젝트 관리자가 볼 수 있습니다.' : '평가를 지웠습니다.');
        } catch (failure) {
            toast('error', explain(failure));
        }
    }

    return (
        <>
            <button type="button" aria-label="좋은 답변" aria-pressed={value === 'good'} title="좋은 답변(관리자에게 질문과 답이 보입니다)" className={buttonClass(value === 'good')} onClick={() => change(value === 'good' ? null : 'good')}>
                <ThumbUpIcon size={14} />
            </button>
            <button type="button" aria-label="나쁜 답변" aria-pressed={value === 'bad'} title="나쁜 답변(관리자에게 질문과 답이 보입니다)" className={buttonClass(value === 'bad')} onClick={() => (value === 'bad' ? change(null) : setWriting(true))}>
                <ThumbDownIcon size={14} />
            </button>
            {writing && <BadRatingDialog message={message} onSave={saveBad} onClose={() => setWriting(false)} />}
        </>
    );
}
