// 같은 출처 API 호출 도구. 세션 쿠키는 브라우저가 보내고, 상태를 바꾸는 요청에는 메모리에만 둔
// CSRF 토큰을 X-CSRF-Token 헤더로 붙인다. 오류는 서버의 고정 코드(detail.code)로 바꿔 던진다.

const UNSAFE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);
let csrfToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;

// 서버가 돌려준 고정 오류 코드와 HTTP 상태를 담는 오류.
export class ApiError extends Error {
    readonly code: string;
    readonly status: number;

    // 오류 코드와 상태를 저장한다.
    constructor(code: string, status: number) {
        super(code);
        this.code = code;
        this.status = status;
    }
}

// 로그인·새로고침 뒤 받은 CSRF 토큰을 메모리에 둔다(저장소·쿠키에 쓰지 않는다).
export function setCsrfToken(token: string | null): void {
    csrfToken = token;
}

// 세션이 끝났을 때(401) 로그인 화면으로 보내는 처리를 등록한다.
export function onUnauthorized(handler: (() => void) | null): void {
    unauthorizedHandler = handler;
}

// 응답 본문에서 고정 오류 코드를 읽는다. JSON이 아니면 HTTP 상태로 만든다.
async function errorCode(response: Response): Promise<string> {
    try {
        const body = await response.json();
        return body?.detail?.code ?? body?.error?.code ?? `HTTP_${response.status}`;
    } catch {
        return `HTTP_${response.status}`;
    }
}

// 요청을 보내고 실패하면 ApiError를 던진다. 성공 응답을 그대로 돌려준다.
export async function request(path: string, options: RequestInit = {}): Promise<Response> {
    const method = (options.method ?? 'GET').toUpperCase();
    const headers = new Headers(options.headers);
    if (UNSAFE_METHODS.has(method) && csrfToken) {
        headers.set('X-CSRF-Token', csrfToken);
    }

    const response = await fetch(path, {...options, method, headers, credentials: 'same-origin'});
    if (response.ok) {
        return response;
    }

    const code = await errorCode(response);
    if (response.status === 401 && unauthorizedHandler && !path.startsWith('/api/auth/login')) {
        unauthorizedHandler();
    }
    throw new ApiError(code, response.status);
}

// JSON 응답을 읽는다. 204면 undefined다.
export async function getJson<T>(path: string): Promise<T> {
    const response = await request(path);
    return (await response.json()) as T;
}

// JSON 본문으로 상태를 바꾸는 요청을 보내고 JSON 응답(없으면 undefined)을 돌려준다.
export async function sendJson<T>(method: string, path: string, body?: unknown): Promise<T> {
    const response = await request(path, {
        method,
        headers: body === undefined ? undefined : {'Content-Type': 'application/json'},
        body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (response.status === 204) {
        return undefined as T;
    }
    return (await response.json()) as T;
}

// Server-Sent Events 이벤트 하나(이름과 JSON으로 읽은 data).
export interface StreamEvent {
    name: string;
    data: unknown;
}

// 빈 줄로 끝난 SSE 블록 하나에서 event·data 줄을 읽는다. data가 없으면 null이다.
function parseEventBlock(block: string): StreamEvent | null {
    let name = 'message';
    const dataLines: string[] = [];
    for (const line of block.split('\n')) {
        if (line.startsWith('event:')) {
            name = line.slice('event:'.length).trim();
        } else if (line.startsWith('data:')) {
            dataLines.push(line.slice('data:'.length).trim());
        }
    }
    if (dataLines.length === 0) {
        return null;
    }
    return {name, data: JSON.parse(dataLines.join('\n'))};
}

// JSON 본문으로 POST하고 SSE 응답을 이벤트마다 onEvent로 넘긴다. 스트림을 열기 전 오류는 ApiError로 던진다.
// signal로 멈추면 fetch·읽기가 AbortError(DOMException)로 끝나고, 서버는 연결 종료로 보고 답변 처리를 취소한다.
export async function postEventStream(path: string, body: unknown, onEvent: (event: StreamEvent) => void, signal?: AbortSignal): Promise<void> {
    const response = await request(path, {
        method: 'POST',
        headers: {'Content-Type': 'application/json', Accept: 'text/event-stream'},
        body: JSON.stringify(body),
        signal,
    });
    if (!response.body) {
        throw new ApiError('STREAM_UNSUPPORTED', response.status);
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    for (;;) {
        const {done, value} = await reader.read();
        if (done) {
            break;
        }
        buffer += decoder.decode(value, {stream: true});
        let boundary = buffer.indexOf('\n\n');
        while (boundary >= 0) {
            const event = parseEventBlock(buffer.slice(0, boundary));
            buffer = buffer.slice(boundary + 2);
            if (event) {
                onEvent(event);
            }
            boundary = buffer.indexOf('\n\n');
        }
    }
}

const MESSAGES: Record<string, string> = {
    AUTHENTICATION_REQUIRED: '로그인이 필요합니다.',
    INVALID_CREDENTIALS: '로그인 ID 또는 비밀번호가 맞지 않습니다.',
    ACCOUNT_LOCKED: '로그인 실패가 반복돼 계정이 잠겼습니다. 잠시 뒤 다시 시도하거나 시스템 관리자에게 문의하세요.',
    CSRF_TOKEN_INVALID: '화면 정보가 오래됐습니다. 새로고침한 뒤 다시 시도하세요.',
    ADMIN_REQUIRED: '시스템 관리자만 할 수 있습니다.',
    PROJECT_ROLE_REQUIRED: '이 프로젝트에서 이 작업을 할 권한이 없습니다.',
    PROJECT_NOT_FOUND: '프로젝트를 찾을 수 없거나 접근 권한이 없습니다.',
    WEAK_PASSWORD: '비밀번호는 12자 이상 128자 이하여야 합니다.',
    INVALID_LOGIN: '로그인 ID는 3~64자의 영문 소문자·숫자·. _ -만 쓸 수 있습니다.',
    LOGIN_TAKEN: '이미 있는 로그인 ID입니다.',
    LAST_SYSTEM_ADMIN: '마지막 시스템 관리자는 해제하거나 비활성화할 수 없습니다.',
    SELF_DEACTIVATION: '자기 계정은 비활성화할 수 없습니다.',
    USER_NOT_FOUND: '해당 로그인 ID의 활성 사용자가 없습니다.',
    ALREADY_MEMBER: '이미 구성원입니다.',
    MEMBER_NOT_FOUND: '구성원이 아닙니다.',
    LAST_PROJECT_ADMIN: '프로젝트에는 관리자 구성원이 한 명 이상 있어야 합니다.',
    UPLOAD_SIZE_LIMIT: '파일이 업로드 최대 크기보다 큽니다.',
    UNSUPPORTED_FILE_TYPE: '지원하지 않는 형식이거나 확장자와 실제 내용이 다른 파일입니다.',
    DOC_FEATURE_NOT_SUPPORTED: '매크로가 있는 Word 파일은 올릴 수 없습니다.',
    XLS_FEATURE_NOT_SUPPORTED: '매크로가 있는 Excel 파일은 올릴 수 없습니다.',
    OFFICE_CONVERSION_FAILED: '구형 Office 파일을 열지 못했습니다. 암호가 있거나 손상된 파일인지 확인하고, DOCX·PPTX·XLSX로 저장해 다시 올리세요.',
    OFFICE_CONVERSION_TIMEOUT: '구형 Office 파일을 바꾸는 시간이 너무 오래 걸립니다. DOCX·PPTX·XLSX로 저장해 다시 올리세요.',
    OFFICE_CONVERTER_UNAVAILABLE: '서버에 구형 Office 변환 프로그램이 없습니다. 관리자에게 문의하세요.',
    HWP_ENCRYPTED: '암호가 걸린 한글 문서는 올릴 수 없습니다.',
    HWPX_ENCRYPTED: '암호가 걸린 한글 문서는 올릴 수 없습니다.',
    HWP_DISTRIBUTION_NOT_SUPPORTED: '배포용 한글 문서는 읽을 수 없습니다. 배포용이 아닌 원본이나 PDF로 올리세요.',
    HWP_SIZE_LIMIT: '한글 문서의 압축 내용이 너무 큽니다.',
    HWP_CELL_LIMIT: '한글 문서의 표가 너무 큽니다(최대 20만 칸).',
    INVALID_HWP_STRUCTURE: '손상됐거나 올바르지 않은 한글 문서입니다.',
    INVALID_HWPX_STRUCTURE: '손상됐거나 올바르지 않은 한글 문서입니다.',
    HWPX_ARCHIVE_LIMIT: '한글 문서의 압축 내용이 너무 크거나 많습니다.',
    TEXT_ENCODING_NOT_SUPPORTED: '글자 인코딩을 알 수 없습니다. UTF-8로 저장해 다시 올리세요.',
    CSV_CELL_LIMIT: 'CSV의 열이나 칸이 너무 많습니다. 파일을 나눠 올리세요.',
    CSV_INVALID_STRUCTURE: 'CSV 형식으로 읽을 수 없는 파일입니다.',
    ARCHIVE_LIMIT: '압축파일 안의 파일이 너무 많거나 큽니다(최대 100개, 풀었을 때 100MB).',
    ARCHIVE_ENCRYPTED: '암호가 걸린 압축파일은 올릴 수 없습니다.',
    ARCHIVE_EMPTY: '압축파일 안에 파일이 없습니다.',
    INVALID_ARCHIVE_STRUCTURE: '손상됐거나 ZIP이 아닌 압축파일입니다.',
    FILENAME_TOO_LONG: '파일 이름이 너무 깁니다(폴더 이름을 합쳐 최대 255자).',
    PARSED_RESULT_SIZE_LIMIT: '문서 내용이 너무 많아 분석 결과를 저장하지 못했습니다. 파일을 나눠 올리세요.',
    PPTX_FEATURE_NOT_SUPPORTED: '매크로가 있는 PowerPoint 파일은 올릴 수 없습니다.',
    XLSX_FEATURE_NOT_SUPPORTED: '매크로가 있는 Excel 파일은 올릴 수 없습니다.',
    PPTX_ARCHIVE_LIMIT: 'PowerPoint 파일의 압축 내용이 너무 크거나 많습니다.',
    XLSX_ARCHIVE_LIMIT: 'Excel 파일의 압축 내용이 너무 크거나 많습니다.',
    INVALID_PPTX_STRUCTURE: '손상됐거나 올바르지 않은 PowerPoint 파일입니다.',
    INVALID_XLSX_STRUCTURE: '손상됐거나 올바르지 않은 Excel 파일입니다.',
    PPTX_SLIDE_LIMIT: '슬라이드 수가 시스템 설정의 최대 슬라이드 수보다 많습니다.',
    PDF_PAGE_LIMIT: 'PDF 쪽수가 시스템 설정의 최대 쪽수보다 많습니다.',
    XLSX_SHEET_LIMIT: '시트가 너무 많습니다(최대 64개).',
    XLSX_CELL_LIMIT: '값이 있는 셀이 너무 많습니다(최대 20만 개).',
    PDF_OCR_RESOURCE_LIMIT: '글자를 읽어야 할 이미지가 너무 큽니다. PDF를 나누거나 해상도를 낮춰 다시 올리세요.',
    STRUCTURE_CELL_OCR_LIMIT: '글자를 읽어야 할 표 칸이 너무 많습니다. PDF를 나눠 올리세요.',
    DOCUMENT_STRUCTURE_CELL_LIMIT: '표 칸이 너무 많습니다. PDF를 나눠 올리세요.',
    DOCUMENT_STRUCTURE_INCOMPLETE: '일부 쪽을 분석하지 못해 처리를 멈췄습니다. 다시 처리해도 실패하면 PDF를 나눠 올리세요.',
    PARSE_TIMEOUT: '분석 제한 시간을 넘었습니다. PDF를 나누거나 시스템 관리자에게 제한 시간을 늘려 달라고 요청하세요.',
    PDF_OCR_REQUIRED: '이 문서는 OCR worker가 필요합니다.',
    OCR_NO_TEXT: '이미지에서 텍스트를 인식하지 못했습니다.',
    OCR_LOW_CONFIDENCE: 'OCR 신뢰도가 낮아 완료 처리하지 않았습니다.',
    RESULT_VIEW_PREPARING: '이전 버전에서 분석한 문서라 결과 화면을 준비하고 있습니다. 잠시 뒤 다시 여세요.',
    COMPARISON_SAME_DOCUMENT: '서로 다른 두 파일을 고르세요.',
    COMPARISON_TEXT_REQUIRED: '글자를 읽지 못한 파일이라 비교할 수 없습니다.',
    COMPARISON_TOO_LARGE: '문서가 너무 크거나 서로 너무 달라 비교를 마치지 못했습니다.',
    DOCUMENT_NOT_FOUND: '파일을 찾을 수 없습니다. 삭제됐을 수 있습니다.',
    RESULT_NOT_READY: '아직 분석이 끝나지 않은 파일입니다.',
    PREVIEW_BUSY: '다른 페이지를 렌더링하고 있습니다. 잠시 뒤 다시 시도하세요.',
    SEARCH_UNAVAILABLE: '검색을 잠시 쓸 수 없습니다(임베딩 모델 준비 중일 수 있음).',
    SEARCH_DISABLED: '이 서버에서는 검색 기능이 꺼져 있습니다.',
    ANSWERS_DISABLED: '이 서버에서는 문서 질문 기능이 꺼져 있습니다.',
    API_KEY_LIMIT: '활성 API 키가 너무 많습니다(최대 50개). 쓰지 않는 키를 폐기하세요.',
    API_KEY_INVALID: 'API 키가 올바르지 않거나 폐기·만료됐습니다.',
    PROJECT_ARCHIVED: '보관한 프로젝트라 바꿀 수 없습니다. 설정에서 보관을 풀면 다시 쓸 수 있습니다.',
    PROJECT_NAME_MISMATCH: '입력한 이름이 프로젝트 이름과 다릅니다.',
    STREAM_INCOMPLETE: '답변 연결이 중간에 끊겼습니다. 다시 질문해 주세요.',
    STREAM_UNSUPPORTED: '이 브라우저에서는 실시간 답변을 받을 수 없습니다.',
    ANSWER_MODEL_UNAVAILABLE: '답변 모델에 연결하지 못했습니다. 잠시 뒤 다시 시도하세요.',
    ANSWER_RATE_LIMITED: '답변 요청이 많습니다. 잠시 뒤 다시 시도하세요.',
    KEYWORD_MODEL_UNAVAILABLE: '제안 모델에 연결하지 못했습니다.',
    KEYWORD_RATE_LIMITED: '제안 요청이 많습니다. 잠시 뒤 다시 시도하세요.',
    CONVERSATION_FULL: '이 대화는 질문 100개에 닿았습니다. 새 대화를 시작하세요.',
    SEARCH_SCOPE_EMPTY: '고른 검색 범위에 검색할 수 있는 파일이 없습니다. 범위를 바꿔 주세요.',
    SEARCH_SCOPE_TOO_LARGE: '고른 검색 범위에 파일이 너무 많습니다. 조건을 더 좁혀 주세요.',
    MESSAGE_NOT_FOUND: '답변을 찾을 수 없습니다.',
    CONVERSATION_BUSY: '같은 대화에 다른 질문을 처리하고 있습니다.',
    CONVERSATION_NOT_FOUND: '대화를 찾을 수 없습니다.',
    ADMIN_DISABLED: '이 서버에서는 답변 기능(Gateway)이 꺼져 있어 모델을 관리할 수 없습니다. 서버에서 docker/setup을 다시 실행하세요.',
    ANSWER_MODEL_NOT_CONFIGURED: '답변 모델이 아직 없습니다. 시스템 관리자가 "답변 모델" 화면에서 등록하면 사용할 수 있습니다.',
    KEYWORD_MODEL_NOT_CONFIGURED: '제안에 쓸 답변 모델이 아직 없습니다.',
    EXTERNAL_UPSTREAM_NOT_ALLOWED: '서버 정책상 외부 모델 제공자를 쓸 수 없습니다.',
    EXTERNAL_UPSTREAM_REQUIRES_HTTPS: '외부 모델 제공자 주소는 https여야 합니다.',
    GATEWAY_ADMIN_FAILED: 'Gateway에 모델을 등록하지 못했습니다.',
    ANSWER_MODEL_TEST_FAILED: '모델 연결 확인에 실패했습니다. 주소·모델 이름·API 키를 확인하세요.',
    ANSWER_MODEL_NOT_FOUND: '제공자에 그 이름의 모델이 없습니다. 모델 이름을 확인하세요(계정에서 쓸 수 있는 모델인지도 확인하세요).',
    ANSWER_MODEL_AUTH_FAILED: 'API 키가 맞지 않거나 권한이 없습니다. API 키를 확인하세요.',
    ANSWER_MODEL_REQUEST_REJECTED: '제공자가 요청을 거부했습니다. 모델 종류와 주소가 맞는지 확인하세요.',
    ANSWER_MODEL_CANNOT_READ_IMAGES: '고른 모델이 이미지를 읽지 못해 저장하지 않았습니다. 이미지를 읽는 모델을 고르거나 페이지 이미지를 끄세요.',
    ANSWER_IMAGES_REJECTED: '답변 모델이 페이지 이미지를 받지 않습니다. 프로젝트 관리자가 설정에서 페이지 이미지를 끄거나 이미지를 읽는 모델을 골라야 합니다.',
    ANSWER_MODEL_UNREACHABLE: '모델 서버에 연결하지 못했습니다. 주소·포트와 네트워크를 확인하세요.',
    AGENT_NOT_FOUND: '에이전트를 찾을 수 없습니다. 관리자가 지웠을 수 있습니다.',
    AGENT_NAME_TAKEN: '같은 이름의 에이전트가 있습니다.',
    AGENT_LIMIT_REACHED: '프로젝트에는 에이전트를 20개까지 만들 수 있습니다.',
    MODEL_NOT_FOUND: '모델을 찾을 수 없습니다.',
    DATABASE_UNAVAILABLE: '데이터베이스에 연결하지 못했습니다.',
    INVALID_REQUEST: '입력 형식이 맞지 않습니다.',
};

// 고정 오류 코드를 한글 안내와 원래 코드로 바꾼다.
export function explainCode(code: string): string {
    const text = MESSAGES[code];
    return text ? `${text} (${code})` : code;
}

// 오류를 한글 안내와 원래 코드로 바꾼다.
export function explain(error: unknown): string {
    if (error instanceof ApiError) {
        return explainCode(error.code);
    }
    if (error instanceof Error) {
        return error.message;
    }
    return String(error);
}
