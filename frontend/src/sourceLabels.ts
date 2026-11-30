// 출처 위치(page_nos)를 파일 형식에 맞는 말로 바꾼다: PowerPoint는 슬라이드, Excel은 시트, 그 밖은 쪽.
// 파서는 슬라이드·시트 순서를 페이지 번호로 저장하므로 번호는 그대로 쓰고 단위만 바꾼다.

// 파일 이름과 페이지 번호 목록으로 "3쪽", "슬라이드 2, 4", "시트 1" 같은 표시를 만든다. 번호가 없으면 빈 글자.
export function pageNumbersLabel(filename: string, pageNos: number[]): string {
    if (!pageNos.length) {
        return '';
    }
    const numbers = pageNos.join(', ');
    const lower = filename.toLowerCase();
    if (lower.endsWith('.pptx')) {
        return `슬라이드 ${numbers}`;
    }
    if (lower.endsWith('.xlsx')) {
        return `시트 ${numbers}`;
    }
    return `${numbers}쪽`;
}
