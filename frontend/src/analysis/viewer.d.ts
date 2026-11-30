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
}

export function mountViewer(
    root: HTMLElement,
    options: {
        apiBase: string;
        call: (path: string) => Promise<Response>;
        explainError: (error: unknown) => string;
    },
): Viewer;
