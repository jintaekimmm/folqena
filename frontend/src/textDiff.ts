// 바뀐 문장에서 달라진 낱말만 강조할 수 있게 글을 조각으로 나눈다.
// 낱말 순서를 유지한 채 가장 많이 겹치는 낱말을 찾고, 나머지를 바뀐 조각으로 표시한다.

// 글 조각 하나. changed면 다른 쪽에 없는 낱말이다.
export interface TextPart {
    text: string;
    changed: boolean;
}

// 이보다 낱말이 많으면 계산하지 않고 강조 없이 보여 준다.
const MAX_WORDS = 800;

// 낱말과 공백을 번갈아 담은 목록으로 나눈다.
function wordsOf(text: string): string[] {
    return text.split(/(\s+)/).filter((word) => word !== '');
}

// 이어진 같은 종류의 조각을 하나로 합친다.
function joinParts(words: string[], kept: boolean[]): TextPart[] {
    const parts: TextPart[] = [];
    words.forEach((word, index) => {
        const changed = !kept[index] && word.trim() !== '';
        const last = parts.at(-1);
        if (last && last.changed === changed) {
            last.text += word;
        } else {
            parts.push({text: word, changed});
        }
    });
    return parts;
}

// 두 글을 조각으로 나눈다. 한쪽이 비었으면 통째로 추가·삭제된 글이라 강조하지 않는다.
export function diffWords(before: string, after: string): {before: TextPart[]; after: TextPart[]} {
    const left = wordsOf(before);
    const right = wordsOf(after);
    if (!left.length || !right.length || left.length > MAX_WORDS || right.length > MAX_WORDS) {
        return {
            before: before ? [{text: before, changed: false}] : [],
            after: after ? [{text: after, changed: false}] : [],
        };
    }

    // common[i][j]는 left의 i번째부터와 right의 j번째부터 순서대로 겹치는 낱말 수의 최댓값이다.
    const common = Array.from({length: left.length + 1}, () => new Array<number>(right.length + 1).fill(0));
    for (let i = left.length - 1; i >= 0; i -= 1) {
        for (let j = right.length - 1; j >= 0; j -= 1) {
            common[i][j] = left[i] === right[j] ? common[i + 1][j + 1] + 1 : Math.max(common[i + 1][j], common[i][j + 1]);
        }
    }

    const keptLeft = new Array<boolean>(left.length).fill(false);
    const keptRight = new Array<boolean>(right.length).fill(false);
    let i = 0;
    let j = 0;
    while (i < left.length && j < right.length) {
        if (left[i] === right[j]) {
            keptLeft[i] = true;
            keptRight[j] = true;
            i += 1;
            j += 1;
        } else if (common[i + 1][j] >= common[i][j + 1]) {
            i += 1;
        } else {
            j += 1;
        }
    }

    return {before: joinParts(left, keptLeft), after: joinParts(right, keptRight)};
}
