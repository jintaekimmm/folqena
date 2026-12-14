// 문서 서랍: 채팅 인용·연관 키워드 출처를 누르면 지금 화면을 떠나지 않고 오른쪽에서 그 문서의 분석 결과를
// 해당 쪽으로 연다. 출처의 문서 참조(source_refs)가 있으면 그 항목을 강조한다(이전에 저장된 인용은 쪽만 연다).
// 원본 받기와 분석 결과 화면으로 크게 보기 버튼을 둔다.
import {Link} from 'react-router';

import {pageNumbersLabel} from '../sourceLabels';
import AnalysisView from './AnalysisView';
import {DownloadIcon} from './icons';
import {Drawer} from './overlay';
import {linkButtonClass} from './ui';

// 서랍으로 열 문서 위치(문서·파일 이름·쪽·제목 경로·강조할 문서 참조·그 출처를 단 답변 줄).
export interface DocumentTarget {
    document_id: string;
    filename: string;
    page_nos: number[];
    heading_path?: string[];
    source_refs?: string[];
    answer_text?: string;
}

// 고른 문서 위치를 서랍으로 연다. target이 없으면 닫혀 있다.
export default function DocumentDrawer({projectId, target, onClose}: {
    projectId: string;
    target: DocumentTarget | null;
    onClose: () => void;
}) {
    const base = `/api/projects/${projectId}`;
    const pages = target ? pageNumbersLabel(target.filename, target.page_nos) : '';
    const heading = target?.heading_path?.join(' › ') ?? '';
    return (
        <Drawer
            open={target !== null}
            onClose={onClose}
            title={target?.filename ?? ''}
            subtitle={[pages, heading].filter(Boolean).join(' · ') || '출처 문서'}
            actions={
                target && (
                    <>
                        <a href={`${base}/documents/${target.document_id}/original`} className={linkButtonClass('secondary', 'sm')}>
                            <DownloadIcon size={14} />
                            원본
                        </a>
                        <Link to={`/projects/${projectId}/files/${target.document_id}`} className={linkButtonClass('ghost', 'sm')}>
                            크게 보기
                        </Link>
                    </>
                )
            }
        >
            {target && <AnalysisView base={base} documentId={target.document_id} initialPage={target.page_nos[0]} focusRefs={target.source_refs} answerText={target.answer_text} compact />}
        </Drawer>
    );
}
