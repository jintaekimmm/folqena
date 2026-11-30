// 프로젝트 이름·설명·아이콘·색 입력칸 묶음. 새 프로젝트 대화상자와 프로젝트 설정 화면이 함께 쓴다.
// 길이 제한은 서버 입력 모델(이름 100자, 설명 300자)과 같다.
import type {ProjectColor, ProjectIconName} from '../types';
import {ProjectAppearancePicker} from './ProjectIcon';
import {inputClass} from './ui';

export const PROJECT_NAME_MAX = 100;
export const PROJECT_DESCRIPTION_MAX = 300;

export interface ProjectDetails {
    name: string;
    description: string;
    icon: ProjectIconName;
    color: ProjectColor;
}

export const EMPTY_PROJECT_DETAILS: ProjectDetails = {name: '', description: '', icon: 'folder', color: 'indigo'};

// 입력값이 저장 가능한지(이름에 공백 아닌 글자가 있는지) 판단한다.
export function detailsValid(details: ProjectDetails): boolean {
    return details.name.trim().length > 0;
}

// 두 입력값이 서버에 저장될 모양(앞뒤 공백 제거)으로 같은지 비교한다.
export function detailsEqual(left: ProjectDetails, right: ProjectDetails): boolean {
    return (
        left.name.trim() === right.name.trim() &&
        left.description.trim() === right.description.trim() &&
        left.icon === right.icon &&
        left.color === right.color
    );
}

// 넓은 화면에서는 왼쪽에 이름·설명, 오른쪽에 아이콘·색 고르기를 둔다.
export default function ProjectDetailsFields({value, onChange, disabled = false, autoFocus = false}: {
    value: ProjectDetails;
    onChange: (next: ProjectDetails) => void;
    disabled?: boolean;
    autoFocus?: boolean;
}) {
    return (
        <div className="grid gap-6 md:grid-cols-[minmax(0,1fr)_17rem]">
            <div className="space-y-4">
                <label className="block text-sm">
                    <span className="mb-1.5 block font-medium text-slate-700">이름</span>
                    <input
                        className={inputClass}
                        value={value.name}
                        maxLength={PROJECT_NAME_MAX}
                        placeholder="예: 2026 도시재생 사업 자료"
                        disabled={disabled}
                        autoFocus={autoFocus}
                        required
                        onChange={(event) => onChange({...value, name: event.target.value})}
                    />
                </label>
                <label className="block text-sm">
                    <span className="mb-1.5 flex items-baseline justify-between font-medium text-slate-700">
                        설명
                        <span className="text-xs font-normal text-slate-400 tabular-nums">
                            {value.description.length}/{PROJECT_DESCRIPTION_MAX}
                        </span>
                    </span>
                    <textarea
                        className={`${inputClass} min-h-24 resize-y`}
                        value={value.description}
                        maxLength={PROJECT_DESCRIPTION_MAX}
                        placeholder="어떤 문서를 모으는 프로젝트인지 적으면 목록과 전환기 검색에 보입니다."
                        disabled={disabled}
                        onChange={(event) => onChange({...value, description: event.target.value})}
                    />
                </label>
            </div>
            <ProjectAppearancePicker
                name={value.name}
                icon={value.icon}
                color={value.color}
                disabled={disabled}
                onIconChange={(icon) => onChange({...value, icon})}
                onColorChange={(color) => onChange({...value, color})}
            />
        </div>
    );
}
