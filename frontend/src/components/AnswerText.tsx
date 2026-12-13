// 답변 본문 표시: 모델이 자주 쓰는 간단한 Markdown(문단·목록·제목·굵게·코드)을 React 요소로 그린다.
// HTML로 해석하지 않으므로(dangerouslySetInnerHTML 없음) 답변 안의 태그는 글자로 보인다.
// 답변 안의 출처 표시([S1])는 onCite가 있으면 누를 수 있는 작은 버튼으로, 없으면 글자 배지로 그린다.
// 표·링크·이미지·중첩 목록은 해석하지 않고 글자 그대로 보여 준다.
import type {ReactNode} from 'react';

// 한 줄 목록 항목: "- ", "* ", "• ", "1. ", "1) "로 시작한다.
const BULLET_ITEM = /^\s*[-*•]\s+(.*)$/;
const NUMBERED_ITEM = /^\s*(\d{1,3})[.)]\s+(.*)$/;
// 제목 줄: "#"~"######" 뒤 공백.
const HEADING = /^\s*#{1,6}\s+(.*)$/;
// 줄 안 표시: **굵게**, `코드`, [S숫자] 출처.
const INLINE_TOKEN = /(\*\*[^*\n]+\*\*|`[^`\n]+`|\[S\d{1,3}\])/g;

type Block =
    | {kind: 'paragraph'; lines: string[]}
    | {kind: 'heading'; text: string}
    | {kind: 'bullets'; items: string[]}
    | {kind: 'numbers'; start: number; items: string[]};

// 답변 글을 빈 줄·목록·제목 기준으로 덩어리로 나눈다. 이어진 같은 종류 목록 줄은 한 목록이 된다.
function splitBlocks(text: string): Block[] {
    const blocks: Block[] = [];

    for (const line of text.split('\n')) {
        const previous = blocks.at(-1);
        const bullet = BULLET_ITEM.exec(line);
        const numbered = NUMBERED_ITEM.exec(line);
        const heading = HEADING.exec(line);

        if (line.trim() === '') {
            blocks.push({kind: 'paragraph', lines: []});
        } else if (heading) {
            blocks.push({kind: 'heading', text: heading[1]});
        } else if (bullet) {
            if (previous?.kind === 'bullets') {
                previous.items.push(bullet[1]);
            } else {
                blocks.push({kind: 'bullets', items: [bullet[1]]});
            }
        } else if (numbered) {
            if (previous?.kind === 'numbers') {
                previous.items.push(numbered[2]);
            } else {
                blocks.push({kind: 'numbers', start: Number(numbered[1]), items: [numbered[2]]});
            }
        } else if (previous?.kind === 'paragraph') {
            previous.lines.push(line);
        } else {
            blocks.push({kind: 'paragraph', lines: [line]});
        }
    }

    return blocks.filter((block) => block.kind !== 'paragraph' || block.lines.length > 0);
}

// 한 줄 안의 굵게·코드·출처 표시를 React 요소로 바꾼다. 나머지는 글자 그대로 둔다.
function renderInline(text: string, onCite?: (sourceId: string) => void): ReactNode[] {
    const parts = text.split(INLINE_TOKEN);

    return parts.map((part, index) => {
        if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
            return <strong key={index} className="font-semibold text-slate-950">{part.slice(2, -2)}</strong>;
        }
        if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
            return <code key={index} className="rounded bg-slate-100 px-1 py-0.5 font-mono text-[13px]">{part.slice(1, -1)}</code>;
        }
        if (/^\[S\d{1,3}\]$/.test(part)) {
            const sourceId = part.slice(1, -1);
            if (onCite) {
                return (
                    <button
                        key={index}
                        type="button"
                        onClick={() => onCite(sourceId)}
                        title={`출처 ${sourceId} 열기`}
                        className="mx-0.5 inline-flex cursor-pointer items-center rounded bg-slate-100 px-1 align-[1px] font-mono text-[11px] font-semibold text-slate-600 transition hover:bg-slate-200 hover:text-slate-900"
                    >
                        {sourceId}
                    </button>
                );
            }
            return <span key={index} className="mx-0.5 rounded bg-slate-100 px-1 align-[1px] font-mono text-[11px] font-semibold text-slate-500">{sourceId}</span>;
        }
        return part;
    });
}

// 답변 글을 덩어리별로 그린다. 문단 안 줄바꿈은 그대로 둔다.
export default function AnswerText({text, className = '', onCite}: {
    text: string;
    className?: string;
    onCite?: (sourceId: string) => void;
}) {
    const blocks = splitBlocks(text);

    return (
        <div className={`space-y-3 text-[15px] leading-7 ${className}`}>
            {blocks.map((block, index) => {
                if (block.kind === 'heading') {
                    return <p key={index} className="font-semibold text-slate-950">{renderInline(block.text, onCite)}</p>;
                }
                if (block.kind === 'bullets') {
                    return (
                        <ul key={index} className="list-disc space-y-1 pl-5 marker:text-slate-400">
                            {block.items.map((item, itemIndex) => (
                                <li key={itemIndex}>{renderInline(item, onCite)}</li>
                            ))}
                        </ul>
                    );
                }
                if (block.kind === 'numbers') {
                    // 모델이 쓴 첫 번호부터 센다(중간에 끊겨 "3."부터 이어 써도 3부터 보인다).
                    return (
                        <ol key={index} start={block.start} className="list-decimal space-y-1 pl-5 marker:text-slate-400">
                            {block.items.map((item, itemIndex) => (
                                <li key={itemIndex}>{renderInline(item, onCite)}</li>
                            ))}
                        </ol>
                    );
                }
                return <p key={index} className="whitespace-pre-wrap">{renderInline(block.lines.join('\n'), onCite)}</p>;
            })}
        </div>
    );
}
