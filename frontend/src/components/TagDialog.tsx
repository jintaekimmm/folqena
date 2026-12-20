// 파일에 태그를 붙이는 대화상자. 한 파일이면 태그를 고치고, 여러 파일이면 적은 태그를 기존 태그에 더한다.
import {type FormEvent, useEffect, useState} from 'react';

import {explain, getJson, sendJson} from '../api';
import type {DocumentStatus, DocumentTag} from '../types';
import {CloseIcon} from './icons';
import {Modal} from './overlay';
import {Button, Notice, inputClass} from './ui';

// 서버가 받는 상한과 같다.
const MAX_TAGS = 10;
const MAX_TAG_LENGTH = 30;

// 이미 있는 태그를 빼고 뒤에 붙인다.
function merged(tags: string[], added: string[]): string[] {
    return [...new Set([...tags, ...added])];
}

export default function TagDialog({base, documents, onClose, onSaved}: {
    base: string;
    documents: DocumentStatus[];
    onClose: () => void;
    onSaved: (saved: number) => void;
}) {
    const single = documents.length === 1;
    const [tags, setTags] = useState<string[]>(single ? documents[0].tags : []);
    const [text, setText] = useState('');
    const [known, setKnown] = useState<string[]>([]);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    // 이미 쓰는 태그를 제안한다. 읽지 못해도 직접 적어 저장할 수 있으므로 오류를 띄우지 않는다.
    useEffect(() => {
        getJson<{items: DocumentTag[]}>(`${base}/tags`)
            .then((page) => setKnown(page.items.map((item) => item.tag)))
            .catch(() => setKnown([]));
    }, [base]);

    // 입력칸의 태그를 목록에 넣는다(쉼표로 여러 개).
    function typed(): string[] {
        return merged(tags, text.split(',').map((tag) => tag.trim()).filter(Boolean));
    }

    // Enter나 추가 버튼으로 입력한 태그를 목록에 옮긴다.
    function add(event: FormEvent) {
        event.preventDefault();
        setTags(typed());
        setText('');
    }

    // 파일마다 차례로 저장한다. 실패한 파일이 있으면 이름과 이유를 보이고 대화상자를 닫지 않는다.
    async function save() {
        const chosen = typed();
        const plans = documents.map((document) => ({document, tags: single ? chosen : merged(document.tags, chosen)}));
        if (chosen.some((tag) => tag.length > MAX_TAG_LENGTH)) {
            setError(`태그는 ${MAX_TAG_LENGTH}자까지 쓸 수 있습니다.`);
            return;
        }
        const overfull = plans.filter((plan) => plan.tags.length > MAX_TAGS);
        if (overfull.length > 0) {
            setError(`태그는 파일마다 ${MAX_TAGS}개까지 붙일 수 있습니다: ${overfull.map((plan) => plan.document.filename).join(', ')}`);
            return;
        }

        setBusy(true);
        setTags(chosen);
        setText('');
        const failures: string[] = [];
        for (const plan of plans) {
            try {
                await sendJson('PUT', `${base}/documents/${plan.document.id}/tags`, {tags: plan.tags});
            } catch (failure) {
                failures.push(`${plan.document.filename}: ${explain(failure)}`);
            }
        }
        setBusy(false);
        if (failures.length > 0) {
            setError(failures.join(' / '));
            return;
        }
        onSaved(plans.length);
    }

    const suggestions = known.filter((tag) => !tags.includes(tag));

    return (
        <Modal
            open
            title={single ? '태그 편집' : `파일 ${documents.length}개에 태그 추가`}
            description={single ? documents[0].filename : '적은 태그를 고른 파일의 기존 태그에 더합니다.'}
            onClose={onClose}
            footer={
                <>
                    <Button onClick={onClose}>닫기</Button>
                    <Button kind="primary" onClick={save} disabled={busy || (!single && typed().length === 0)}>{busy ? '저장하는 중…' : '저장'}</Button>
                </>
            }
        >
            <div className="space-y-3">
                {error && <Notice kind="error">{error}</Notice>}
                <ul aria-label="붙일 태그" className="flex flex-wrap gap-1.5">
                    {tags.map((tag) => (
                        <li key={tag} className="inline-flex items-center gap-1 rounded-md bg-slate-100 py-1 pr-1 pl-2 text-[12.5px] text-slate-700">
                            {tag}
                            <button type="button" aria-label={`${tag} 빼기`} onClick={() => setTags(tags.filter((item) => item !== tag))} className="cursor-pointer rounded p-0.5 text-slate-400 hover:text-slate-800">
                                <CloseIcon size={11} />
                            </button>
                        </li>
                    ))}
                </ul>
                <form onSubmit={add} className="flex gap-2">
                    <input aria-label="새 태그" value={text} maxLength={200} onChange={(event) => setText(event.target.value)} placeholder="태그(쉼표로 여러 개)" className={inputClass} autoFocus />
                    <Button type="submit" disabled={!text.trim()}>추가</Button>
                </form>
                {suggestions.length > 0 && (
                    <div className="flex max-h-24 flex-wrap gap-1.5 overflow-y-auto">
                        {suggestions.map((tag) => (
                            <button key={tag} type="button" onClick={() => setTags(merged(tags, [tag]))} className="cursor-pointer rounded-md px-2 py-1 text-[12.5px] text-slate-600 ring-1 ring-slate-200 ring-inset hover:bg-slate-50">
                                + {tag}
                            </button>
                        ))}
                    </div>
                )}
            </div>
        </Modal>
    );
}
