// analysis/viewer.js(기존 검수 화면을 옮긴 모듈)의 공개 함수 형식.

export interface ViewerDocument {
    id: string;
    filename: string;
    status: string;
}

export interface Viewer {
    showPreview(item: ViewerDocument, payload: unknown, initialPage?: number | null): void;
    clearPreview(): void;
    current(): {document: ViewerDocument | null; payload: unknown};
    showPage(pageNo: number): void;
    // 문서 참조들을 강조하고 첫 위치로 스크롤한다. 이 쪽에서 강조한 것이 있으면 true.
    // answerText를 주면 인용한 표 칸 중 그 글과 숫자가 같거나 칸 글자가 그 글에 그대로 있는 칸을 따로 표시한다.
    focusReferences(references: string[], answerText?: string): boolean;
}

// 글에서 표 칸과 맞춰 볼 숫자(4자리 이상, 연도 제외)를 뽑는다. 콤마·소수점 끝 0은 지우고 날짜·전화번호는 통째로 읽는다.
export function answerNumbers(text: string): Set<string>;

export function mountViewer(
    root: HTMLElement,
    options: {
        apiBase: string;
        call: (path: string) => Promise<Response>;
        explainError: (error: unknown) => string;
    },
): Viewer;
