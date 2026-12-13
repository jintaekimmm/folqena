// 시스템 설정 화면(시스템 관리자): 문서 분석·사용량 기록·로그인 보안 세 구역을 따로 보고 저장한다.
// 설정 하나가 한 줄이며 왼쪽에 이름·설명·기본값, 오른쪽에 그 설정의 입력칸이 있다(SettingRow).
// 서버가 돌려준 범위로 입력칸을 제한하고, 저장하면 그 구역만 PUT /api/admin/system-settings/<구역>으로 보낸다.
import {type FormEvent, type ReactNode, useCallback, useEffect, useState} from 'react';

import {explain, getJson, sendJson} from '../../api';
import {useToast} from '../../components/toast';
import {Button, Card, Loading, Notice, PageHeader, SettingRow, Spinner, formatTime} from '../../components/ui';
import type {DocumentSettings, SecuritySettings, SettingRange, SystemSettings, UsageSettings} from '../../types';

const SECONDS_PER_MINUTE = 60;
const BYTES_PER_MEGABYTE = 1024 * 1024;

type Section = 'documents' | 'usage' | 'security';
type Draft = Record<string, string>;

// 입력칸 글자(화면 단위)를 서버 단위 정수로 바꾸는 배율. 분·MB처럼 단위가 다른 항목만 둔다.
const SCALE: Record<string, number> = {
    parse_timeout_seconds: SECONDS_PER_MINUTE,
    max_upload_bytes: BYTES_PER_MEGABYTE,
};

// 서버 값을 화면 단위 글자로 바꾼다.
function toInput(field: string, value: number): string {
    return String(Math.round(value / (SCALE[field] ?? 1)));
}

// 화면 단위 글자를 서버 값으로 바꾼다.
function fromInput(field: string, text: string): number {
    return Number(text) * (SCALE[field] ?? 1);
}

// 구역 값(서버 단위 숫자·불린)에서 숫자 항목만 입력칸 글자 상태로 바꾼다.
function draftOf(values: object): Draft {
    const draft: Draft = {};
    for (const [field, value] of Object.entries(values)) {
        if (typeof value === 'number') {
            draft[field] = toInput(field, value);
        }
    }
    return draft;
}

// 입력칸 글자 상태를 서버에 보낼 숫자 값으로 바꾼다.
function valuesOf(draft: Draft): Record<string, number> {
    const values: Record<string, number> = {};
    for (const [field, text] of Object.entries(draft)) {
        values[field] = fromInput(field, text);
    }
    return values;
}

// 입력칸 글자가 서버 값과 같은지 본다.
function sameAs(draft: Draft, values: object): boolean {
    return Object.entries(draftOf(values)).every(([field, text]) => Number(draft[field]) === Number(text));
}

// 숫자 입력칸과 단위를 한 테두리로 묶는다. 브라우저 기본 증감 화살표는 숨기고 숫자는 단위 쪽(오른쪽)에 붙인다.
// 테두리 색·초점 표시는 다른 입력칸(inputClass)과 같다. 단위 칸 배경이 안쪽 테두리를 덮지 않도록 실제 border를 쓴다.
const NUMBER_GROUP_CLASS =
    'flex w-40 items-stretch overflow-hidden rounded-md border border-slate-200 bg-white transition-shadow focus-within:border-slate-400 focus-within:shadow-[0_0_0_3px_rgb(9_9_11/.06)] has-[:disabled]:bg-slate-50';
const NUMBER_INPUT_CLASS =
    'min-w-0 flex-1 border-0 bg-transparent px-3 py-[6px] text-right text-[13.5px] tabular-nums text-slate-900 focus:outline-none disabled:text-slate-500 [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none';
const NUMBER_UNIT_CLASS =
    'flex min-w-11 items-center justify-center border-l border-slate-200 bg-slate-50 px-2.5 text-[12.5px] text-slate-500';

// 설명 아래 줄에 기본값을 붙인다.
function WithDefault({description, fallback}: {description: ReactNode; fallback: string}) {
    return (
        <>
            {description}
            <span className="mt-1.5 block text-xs text-slate-400">기본값 {fallback}</span>
        </>
    );
}

// 숫자 설정 한 줄: 왼쪽 이름·설명·기본값, 오른쪽 단위가 붙은 숫자 입력칸과 허용 범위.
function NumberRow({title, description, field, unit, draft, onChange, range, defaults, disabled}: {
    title: string;
    description: ReactNode;
    field: string;
    unit: string;
    draft: Draft;
    onChange: (next: Draft) => void;
    range: SettingRange;
    defaults: object;
    disabled: boolean;
}) {
    const minimum = toInput(field, range.minimum);
    const maximum = toInput(field, range.maximum);
    const fallback = draftOf(defaults)[field];
    return (
        <SettingRow control="narrow" title={title} description={<WithDefault description={description} fallback={`${fallback}${unit}`} />}>
            <div className={NUMBER_GROUP_CLASS}>
                <input
                    aria-label={`${title}(${unit})`}
                    className={NUMBER_INPUT_CLASS}
                    type="number"
                    inputMode="numeric"
                    min={minimum}
                    max={maximum}
                    step={1}
                    required
                    disabled={disabled}
                    value={draft[field] ?? ''}
                    onChange={(event) => onChange({...draft, [field]: event.target.value})}
                />
                <span className={NUMBER_UNIT_CLASS} aria-hidden="true">{unit}</span>
            </div>
            <p className="text-xs text-slate-500">{minimum}~{maximum}{unit}</p>
        </SettingRow>
    );
}

// 구역 아래쪽의 저장·기본값 버튼 줄.
function SectionFooter({busy, unchanged, onDefault}: {busy: boolean; unchanged: boolean; onDefault: () => void}) {
    return (
        <div className="-mx-5 -mb-5 mt-2 flex flex-wrap justify-end gap-2 border-t border-slate-100 px-5 py-3">
            <Button type="button" disabled={busy} onClick={onDefault}>기본값으로</Button>
            <Button type="submit" kind="primary" disabled={busy || unchanged}>
                {busy && <Spinner className="h-3.5 w-3.5" />}
                저장
            </Button>
        </div>
    );
}

// 시스템 설정을 읽어 세 구역으로 보여 주고, 구역마다 따로 저장한다.
export default function SystemSettingsPage() {
    const toast = useToast();
    const [settings, setSettings] = useState<SystemSettings | null>(null);
    const [documents, setDocuments] = useState<Draft>({});
    const [autoRetry, setAutoRetry] = useState(false);
    const [usage, setUsage] = useState<Draft>({});
    const [security, setSecurity] = useState<Draft>({});
    const [busy, setBusy] = useState<Section | null>(null);
    const [error, setError] = useState('');

    // 입력칸을 서버 값으로 맞춘다.
    function fill(next: SystemSettings) {
        setSettings(next);
        setDocuments(draftOf(next.current.documents));
        setAutoRetry(next.current.documents.auto_retry);
        setUsage(draftOf(next.current.usage));
        setSecurity(draftOf(next.current.security));
    }

    // 서버의 현재 값을 읽는다.
    const load = useCallback(async () => {
        try {
            fill(await getJson<SystemSettings>('/api/admin/system-settings'));
        } catch (failure) {
            setError(explain(failure));
        }
    }, []);

    useEffect(() => {
        load();
    }, [load]);

    // 한 구역을 저장한다. 성공하면 서버가 돌려준 전체 설정으로 입력칸을 다시 맞춘다.
    async function save(section: Section, body: DocumentSettings | UsageSettings | SecuritySettings, done: string) {
        setBusy(section);
        setError('');
        try {
            fill(await sendJson<SystemSettings>('PUT', `/api/admin/system-settings/${section}`, body));
            toast('success', done);
        } catch (failure) {
            setError(explain(failure));
        } finally {
            setBusy(null);
        }
    }

    // 문서 분석 구역을 저장한다.
    function saveDocuments(event: FormEvent) {
        event.preventDefault();
        save('documents', {...valuesOf(documents), auto_retry: autoRetry} as DocumentSettings, '문서 분석 설정을 저장했습니다.');
    }

    // 사용량 기록 구역을 저장한다.
    function saveUsage(event: FormEvent) {
        event.preventDefault();
        save('usage', valuesOf(usage) as unknown as UsageSettings, '사용량 기록 설정을 저장했습니다.');
    }

    // 로그인·보안 구역을 저장한다.
    function saveSecurity(event: FormEvent) {
        event.preventDefault();
        save('security', valuesOf(security) as unknown as SecuritySettings, '로그인·보안 설정을 저장했습니다.');
    }

    const header = <PageHeader title="시스템 설정" description="모든 프로젝트에 함께 적용되는 설정입니다." />;

    if (!settings) {
        return (
            <div className="space-y-6">
                {header}
                <Notice kind="error">{error}</Notice>
                {!error && <Loading>설정을 불러오는 중…</Loading>}
            </div>
        );
    }

    const {current, defaults, ranges} = settings;
    const locked = busy !== null;
    const documentsUnchanged = sameAs(documents, current.documents) && autoRetry === current.documents.auto_retry;

    return (
        <div className="space-y-6">
            {header}
            <Notice kind="error">{error}</Notice>
            <p className="text-xs text-slate-500">마지막 변경: {settings.updated_at ? formatTime(settings.updated_at) : '바꾼 적 없음(기본값 사용)'}</p>

            <Card title="문서 분석" description="다음에 업로드하거나 분석을 시작하는 문서부터 적용합니다. 이미 분석 중인 문서는 시작할 때의 설정을 씁니다.">
                <form onSubmit={saveDocuments}>
                    <NumberRow
                        title="분석 제한 시간"
                        description="문서 하나를 분석(텍스트 추출·OCR)하는 데 쓸 수 있는 기본 시간입니다. PDF는 아래 쪽당 추가 시간을 더합니다. 넘으면 PARSE_TIMEOUT으로 실패합니다."
                        field="parse_timeout_seconds" unit="분" draft={documents} onChange={setDocuments}
                        range={ranges.documents.parse_timeout_seconds} defaults={defaults.documents} disabled={locked}
                    />
                    <NumberRow
                        title="PDF 쪽당 추가 시간"
                        description="PDF는 분석 제한 시간에 이 시간 × 쪽수를 더합니다(최대 60분). 쪽이 많은 스캔 PDF가 느린 CPU에서 시간 초과로 실패하지 않게 합니다. 0이면 쪽수와 관계없이 분석 제한 시간만 씁니다."
                        field="parse_timeout_per_page_seconds" unit="초" draft={documents} onChange={setDocuments}
                        range={ranges.documents.parse_timeout_per_page_seconds} defaults={defaults.documents} disabled={locked}
                    />
                    <NumberRow
                        title="PDF 최대 쪽수"
                        description="이보다 쪽이 많은 PDF는 PDF_PAGE_LIMIT으로 실패합니다. 늘리면 분석 시간과 메모리도 늘어나므로 분석 제한 시간도 함께 늘립니다."
                        field="pdf_max_pages" unit="쪽" draft={documents} onChange={setDocuments}
                        range={ranges.documents.pdf_max_pages} defaults={defaults.documents} disabled={locked}
                    />
                    <NumberRow
                        title="PPTX 최대 슬라이드"
                        description="이보다 슬라이드가 많은 PPTX는 PPTX_SLIDE_LIMIT으로 실패합니다."
                        field="pptx_max_slides" unit="장" draft={documents} onChange={setDocuments}
                        range={ranges.documents.pptx_max_slides} defaults={defaults.documents} disabled={locked}
                    />
                    <NumberRow
                        title="Office 그림 OCR 최대"
                        description='DOCX·PPTX·XLSX 하나에서 OCR로 읽을 그림 수입니다. 넘는 그림은 읽지 않고 "검토 필요"로 남깁니다. 0이면 그림을 읽지 않습니다.'
                        field="office_max_images" unit="개" draft={documents} onChange={setDocuments}
                        range={ranges.documents.office_max_images} defaults={defaults.documents} disabled={locked}
                    />
                    <NumberRow
                        title="업로드 최대 크기"
                        description="이보다 큰 파일은 업로드할 때 거부합니다."
                        field="max_upload_bytes" unit="MB" draft={documents} onChange={setDocuments}
                        range={ranges.documents.max_upload_bytes} defaults={defaults.documents} disabled={locked}
                    />
                    <SettingRow
                        control="narrow"
                        title="실패한 문서 자동 재시도"
                        description={<WithDefault fallback="사용 안 함" description={<>파일 저장소 연결 실패처럼 일시적인 오류가 났거나 분석 도중 worker가 멈춰 끊긴 문서를 최대 {settings.document_max_attempts}번까지 다시 처리합니다. 끄면 바로 실패로 남고 파일 화면에서 직접 다시 처리합니다. 문서 자체 문제(손상·암호·시간 초과 등)는 켜도 다시 시도하지 않습니다.</>} />}
                    >
                        <label className="inline-flex cursor-pointer items-center gap-2 text-sm text-slate-900">
                            <input type="checkbox" aria-label="실패한 문서 자동 재시도" className="h-4 w-4 cursor-pointer accent-slate-900" checked={autoRetry} disabled={locked} onChange={(event) => setAutoRetry(event.target.checked)} />
                            사용
                        </label>
                    </SettingRow>
                    <SectionFooter busy={locked} unchanged={documentsUnchanged} onDefault={() => {
                        setDocuments(draftOf(defaults.documents));
                        setAutoRetry(defaults.documents.auto_retry);
                    }} />
                </form>
            </Card>

            <Card title="사용량 기록" description="채팅·답변 실행과 모델 호출 기록을 얼마나 남길지 정합니다.">
                <form onSubmit={saveUsage}>
                    <NumberRow
                        title="보관 기간"
                        description="이 기간보다 오래된 사용량 기록을 worker가 1시간마다 삭제합니다. 삭제한 기록은 사용량 화면에서도 사라지고 되돌릴 수 없습니다. 0이면 삭제하지 않습니다."
                        field="retention_days" unit="일" draft={usage} onChange={setUsage}
                        range={ranges.usage.retention_days} defaults={defaults.usage} disabled={locked}
                    />
                    <SectionFooter busy={locked} unchanged={sameAs(usage, current.usage)} onDefault={() => setUsage(draftOf(defaults.usage))} />
                </form>
            </Card>

            <Card title="로그인·보안" description="로그인 실패 잠금과 로그인 유지 시간을 정합니다. 다음 로그인·요청부터 적용합니다.">
                <form onSubmit={saveSecurity}>
                    <NumberRow
                        title="잠금까지 실패 횟수"
                        description="비밀번호를 이 횟수만큼 연속으로 틀리면 계정을 잠급니다."
                        field="login_max_failures" unit="번" draft={security} onChange={setSecurity}
                        range={ranges.security.login_max_failures} defaults={defaults.security} disabled={locked}
                    />
                    <NumberRow
                        title="잠금 시간"
                        description="잠긴 동안에는 맞는 비밀번호로도 로그인할 수 없습니다. 시스템 관리자가 비밀번호를 재설정하면 바로 풀립니다."
                        field="login_lock_minutes" unit="분" draft={security} onChange={setSecurity}
                        range={ranges.security.login_lock_minutes} defaults={defaults.security} disabled={locked}
                    />
                    <NumberRow
                        title="활동 없을 때 로그아웃"
                        description="이 시간 동안 아무 요청이 없으면 로그아웃합니다."
                        field="session_idle_hours" unit="시간" draft={security} onChange={setSecurity}
                        range={ranges.security.session_idle_hours} defaults={defaults.security} disabled={locked}
                    />
                    <NumberRow
                        title="최대 로그인 유지"
                        description="활동과 관계없이 이 기간이 지나면 다시 로그인해야 합니다. 바꾼 뒤 새로 로그인한 세션부터 적용됩니다."
                        field="session_max_days" unit="일" draft={security} onChange={setSecurity}
                        range={ranges.security.session_max_days} defaults={defaults.security} disabled={locked}
                    />
                    <SectionFooter busy={locked} unchanged={sameAs(security, current.security)} onDefault={() => setSecurity(draftOf(defaults.security))} />
                </form>
            </Card>
        </div>
    );
}
