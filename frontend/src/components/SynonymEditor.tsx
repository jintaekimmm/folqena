// 프로젝트 동의어 사전 편집기. 한 줄이 한 묶음이고 같은 뜻의 말을 쉼표로 나눈다(예: 월급, 급여, 임금).
// 다른 프로젝트·기본 사전·텍스트 파일에서 불러와 합치고, 파일로 내보낼 수 있다. 관리자만 저장한다.
import {type ChangeEvent, useEffect, useRef, useState} from 'react';

import {explain, getJson, sendJson} from '../api';
import type {Project} from '../types';
import {DownloadIcon, UploadIcon} from './icons';
import {useToast} from './toast';
import {Button, Card, Notice, inputClass} from './ui';

// 자주 쓰는 업무 용어 묶음(불러와서 고쳐 쓴다).
const PRESET: string[][] = [
    ['월급', '급여', '임금', '보수', '봉급'],
    ['연봉', '연간 급여', '총급여'],
    ['원천징수', '원천세'],
    ['퇴직금', '퇴직급여'],
    ['직원', '임직원', '근로자', '종업원'],
    ['휴가', '연차', '휴무'],
    ['예산', '사업비', '재원'],
    ['비용', '경비', '지출'],
    ['매출', '수익', '판매액'],
    ['세금', '조세', '세액'],
    ['계약', '협약', '약정'],
    ['일정', '기간', '기한', '마감'],
    ['회사', '법인', '기업'],
    ['대표', '대표자', '대표이사'],
    ['주소', '소재지'],
    ['사업자등록번호', '사업자번호'],
    ['견적서', '견적'],
    ['청구서', '인보이스', 'invoice'],
    ['보고서', '리포트', 'report'],
    ['회의록', '회의 결과'],
];

// 묶음 목록을 편집 글(한 줄 한 묶음)로 바꾼다.
function toText(groups: string[][]): string {
    return groups.map((group) => group.join(', ')).join('\n');
}

// 편집 글을 묶음 목록으로 읽는다. 단어가 2개 미만인 줄은 뺀다.
function toGroups(text: string): string[][] {
    return text
        .split('\n')
        .map((line) => [...new Set(line.split(/[,，\t]/).map((term) => term.trim()).filter(Boolean))])
        .filter((group) => group.length >= 2);
}

// 기존 묶음에 새 묶음을 합친다. 같은 단어가 있는 묶음끼리는 하나로 합친다.
function mergeGroups(current: string[][], incoming: string[][]): string[][] {
    const merged = current.map((group) => [...group]);
    for (const group of incoming) {
        const target = merged.find((existing) => existing.some((term) => group.includes(term)));
        if (target) {
            for (const term of group) {
                if (!target.includes(term)) {
                    target.push(term);
                }
            }
        } else {
            merged.push([...group]);
        }
    }
    return merged;
}

// 동의어 사전을 보여 주고 고친다.
export default function SynonymEditor({projectId, canEdit}: {projectId: string; canEdit: boolean}) {
    const toast = useToast();
    const path = `/api/projects/${projectId}/synonyms`;
    const [text, setText] = useState('');
    const [saved, setSaved] = useState('');
    const [projects, setProjects] = useState<Project[]>([]);
    const [source, setSource] = useState('');
    const [error, setError] = useState('');
    const fileInput = useRef<HTMLInputElement>(null);

    useEffect(() => {
        // 지금 사전과 불러올 수 있는 다른 프로젝트 목록을 읽는다.
        async function load() {
            try {
                const loaded = toText((await getJson<{groups: string[][]}>(path)).groups);
                setText(loaded);
                setSaved(loaded);
                const all = await getJson<Project[]>('/api/projects');
                setProjects(all.filter((project) => project.id !== projectId));
            } catch (failure) {
                setError(explain(failure));
            }
        }

        load();
    }, [path, projectId]);

    // 불러온 묶음을 지금 편집 글에 합친다.
    function merge(incoming: string[][], label: string) {
        setText(toText(mergeGroups(toGroups(text), incoming)));
        toast('info', `${label}에서 ${incoming.length}개 묶음을 합쳤습니다. 저장해야 적용됩니다.`);
    }

    // 고른 프로젝트의 사전을 불러와 합친다.
    async function importProject() {
        const project = projects.find((item) => item.id === source);
        if (!project) {
            return;
        }
        try {
            merge((await getJson<{groups: string[][]}>(`/api/projects/${project.id}/synonyms`)).groups, `'${project.name}'`);
        } catch (failure) {
            setError(explain(failure));
        }
    }

    // 텍스트 파일(한 줄 한 묶음, 쉼표 구분)을 읽어 합친다.
    async function importFile(event: ChangeEvent<HTMLInputElement>) {
        const file = event.target.files?.[0];
        event.target.value = '';
        if (file) {
            merge(toGroups(await file.text()), '파일');
        }
    }

    // 지금 편집 글을 텍스트 파일로 내려받는다.
    function exportFile() {
        const url = URL.createObjectURL(new Blob([text + '\n'], {type: 'text/plain;charset=utf-8'}));
        const link = document.createElement('a');
        link.href = url;
        link.download = 'synonyms.txt';
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    // 편집 글을 저장한다(서버가 정리한 결과로 다시 채운다).
    async function save() {
        try {
            const result = await sendJson<{groups: string[][]}>('PUT', path, {groups: toGroups(text)});
            const cleaned = toText(result.groups);
            setText(cleaned);
            setSaved(cleaned);
            setError('');
            toast('success', `동의어 사전을 저장했습니다(${result.groups.length}개 묶음).`);
        } catch (failure) {
            setError(explain(failure));
        }
    }

    const count = toGroups(text).length;
    return (
        <Card
            title="동의어 사전"
            description="질문에 한 단어라도 들어 있으면 같은 줄의 다른 말로도 문서를 찾습니다. 예: '월급'으로 물어도 '급여'가 적힌 문서를 찾습니다."
            actions={canEdit && <Button kind="primary" onClick={save} disabled={text === saved}>사전 저장</Button>}
        >
            <div className="space-y-3">
                <Notice kind="error">{error}</Notice>
                <textarea
                    aria-label="동의어 사전"
                    value={text}
                    onChange={(event) => setText(event.target.value)}
                    readOnly={!canEdit}
                    rows={10}
                    spellCheck={false}
                    placeholder={'한 줄에 한 묶음, 같은 뜻의 말을 쉼표로 나눕니다.\n월급, 급여, 임금, 보수\n예산, 사업비, 재원'}
                    className={`${inputClass} font-mono text-[13px] leading-6`}
                />
                <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    <span className="mr-auto">{count}개 묶음{text !== saved ? ' · 저장하지 않은 변경 있음' : ''}</span>
                    {canEdit && (
                        <>
                            <select aria-label="불러올 프로젝트" value={source} onChange={(event) => setSource(event.target.value)} className={`${inputClass} w-48 cursor-pointer py-1.5 text-xs`}>
                                <option value="">다른 프로젝트 선택</option>
                                {projects.map((project) => (
                                    <option key={project.id} value={project.id}>{project.name}</option>
                                ))}
                            </select>
                            <Button size="sm" onClick={importProject} disabled={!source}>프로젝트에서 불러오기</Button>
                            <Button size="sm" onClick={() => merge(PRESET, '기본 사전')}>기본 사전 불러오기</Button>
                            <Button size="sm" icon={<UploadIcon size={14} />} onClick={() => fileInput.current?.click()}>파일 불러오기</Button>
                            <input ref={fileInput} type="file" accept=".txt,.csv,text/plain" className="sr-only" aria-label="동의어 파일" onChange={importFile} />
                        </>
                    )}
                    <Button size="sm" icon={<DownloadIcon size={14} />} onClick={exportFile} disabled={!text.trim()}>내보내기</Button>
                </div>
            </div>
        </Card>
    );
}
