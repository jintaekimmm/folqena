// 분석 결과 화면: 업로드 파일을 어떻게 읽었는지(OCR 신뢰도·페이지별 본문·출처 영역)를 원본 페이지 이미지와
// 함께 보여 준다. 보기는 AnalysisView 부품이 맡는다.
import {useState} from 'react';
import {Link, useParams} from 'react-router';

import AnalysisView from '../components/AnalysisView';
import {BackIcon, DownloadIcon} from '../components/icons';
import {StatusBadge, formatBytes, formatTime, linkButtonClass} from '../components/ui';
import type {DocumentStatus} from '../types';
import {projectApi, useProject} from './ProjectLayout';

// 문서 상태 줄과 분석 결과 보기를 그린다.
export default function AnalysisPage() {
    const project = useProject();
    const base = projectApi(project);
    const {documentId = ''} = useParams();
    const [info, setInfo] = useState<DocumentStatus | null>(null);

    return (
        <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-3">
                <Link to=".." relative="path" className={linkButtonClass('ghost', 'sm')}>
                    <BackIcon size={14} />
                    파일 목록
                </Link>
                {info && (
                    <>
                        <StatusBadge status={info.status} />
                        <span className="text-sm text-slate-500">{formatBytes(info.size_bytes)} · {formatTime(info.created_at)}</span>
                        <a href={`${base}/documents/${info.id}/original`} className={`${linkButtonClass('secondary', 'sm')} ml-auto`}>
                            <DownloadIcon size={14} />
                            원본 다운로드
                        </a>
                    </>
                )}
            </div>
            <AnalysisView base={base} documentId={documentId} onInfo={setInfo} />
        </div>
    );
}
