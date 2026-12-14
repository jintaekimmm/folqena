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
    focusReferences(references: string[]): boolean;
}

export function mountViewer(
    root: HTMLElement,
    options: {
        apiBase: string;
        call: (path: string) => Promise<Response>;
        explainError: (error: unknown) => string;
    },
): Viewer;
