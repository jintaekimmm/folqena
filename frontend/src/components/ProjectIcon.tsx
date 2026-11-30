// 프로젝트 아이콘·색 목록과 표시 부품, 아이콘·색 고르기 부품.
// 아이콘·색 이름은 서버 허용 목록(src/api/services/projects.py의 ProjectIconName·ProjectColor)과 같아야 한다.
// Tailwind가 클래스를 찾을 수 있도록 색별 클래스는 문자열 그대로 적는다.
import {
    BookOpenText,
    Briefcase,
    Buildings,
    ChartLineUp,
    Cube,
    Flask,
    Folder,
    Globe,
    type Icon as PhosphorIcon,
    Megaphone,
    Scales,
    ShieldCheck,
    UsersThree,
} from '@phosphor-icons/react';

import type {ProjectColor, ProjectIconName} from '../types';

// 아이콘 이름별 Phosphor 그림. 프로젝트 타일에는 두 톤(duotone)으로 그린다.
const ICON_GLYPHS: Record<ProjectIconName, PhosphorIcon> = {
    folder: Folder,
    book: BookOpenText,
    briefcase: Briefcase,
    building: Buildings,
    scale: Scales,
    chart: ChartLineUp,
    shield: ShieldCheck,
    flask: Flask,
    cube: Cube,
    people: UsersThree,
    globe: Globe,
    megaphone: Megaphone,
};

// 고르기 화면에 보이는 아이콘 이름(용도 예시). 순서가 고르기 목록 순서다.
export const PROJECT_ICONS: {name: ProjectIconName; label: string}[] = [
    {name: 'folder', label: '일반'},
    {name: 'book', label: '규정·매뉴얼'},
    {name: 'briefcase', label: '사업·영업'},
    {name: 'building', label: '시설·건설'},
    {name: 'scale', label: '법무·계약'},
    {name: 'chart', label: '재무·성과'},
    {name: 'shield', label: '보안·감사'},
    {name: 'flask', label: '연구·개발'},
    {name: 'cube', label: '제품·기술'},
    {name: 'people', label: '인사·조직'},
    {name: 'globe', label: '해외·대외'},
    {name: 'megaphone', label: '홍보·마케팅'},
];

// 색별 타일(아주 옅은 배경·진한 아이콘·옅은 테두리)과 고르기 동그라미(진한 배경) 클래스.
const COLOR_STYLES: Record<ProjectColor, {tile: string; swatch: string; label: string}> = {
    slate: {tile: 'bg-slate-50 text-slate-600 ring-slate-600/15', swatch: 'bg-slate-500', label: '회색'},
    blue: {tile: 'bg-sky-50 text-sky-600 ring-sky-600/15', swatch: 'bg-sky-500', label: '하늘'},
    indigo: {tile: 'bg-indigo-50 text-indigo-600 ring-indigo-600/15', swatch: 'bg-indigo-500', label: '남색'},
    violet: {tile: 'bg-violet-50 text-violet-600 ring-violet-600/15', swatch: 'bg-violet-500', label: '보라'},
    rose: {tile: 'bg-rose-50 text-rose-600 ring-rose-600/15', swatch: 'bg-rose-500', label: '분홍'},
    orange: {tile: 'bg-orange-50 text-orange-600 ring-orange-600/15', swatch: 'bg-orange-500', label: '주황'},
    emerald: {tile: 'bg-emerald-50 text-emerald-600 ring-emerald-600/15', swatch: 'bg-emerald-500', label: '초록'},
    teal: {tile: 'bg-teal-50 text-teal-600 ring-teal-600/15', swatch: 'bg-teal-500', label: '청록'},
};

export const PROJECT_COLORS = Object.keys(COLOR_STYLES) as ProjectColor[];

type TileSize = 'xs' | 'sm' | 'md' | 'lg' | 'xl';

const TILE_SIZES: Record<TileSize, {box: string; icon: number; dot: string}> = {
    xs: {box: 'h-5 w-5 rounded-[5px]', icon: 13, dot: 'h-1.5 w-1.5'},
    sm: {box: 'h-7 w-7 rounded-md', icon: 15, dot: 'h-2 w-2'},
    md: {box: 'h-9 w-9 rounded-lg', icon: 18, dot: 'h-2 w-2'},
    lg: {box: 'h-11 w-11 rounded-lg', icon: 21, dot: 'h-2.5 w-2.5'},
    xl: {box: 'h-14 w-14 rounded-xl', icon: 26, dot: 'h-3 w-3'},
};

// 아이콘 그림 하나(타일 없이). 모르는 이름이면 폴더를 그린다.
export function ProjectGlyph({icon, size = 18, weight = 'duotone'}: {icon: ProjectIconName; size?: number; weight?: 'duotone' | 'regular'}) {
    const Glyph = ICON_GLYPHS[icon] ?? Folder;
    return <Glyph size={size} weight={weight} aria-hidden="true" />;
}

// 프로젝트가 고른 아이콘을 고른 색 타일 위에 그린다. 모르는 값이면 기본 아이콘·색을 쓴다.
export function ProjectIcon({icon, color, size = 'md'}: {icon: ProjectIconName; color: ProjectColor; size?: TileSize}) {
    const style = COLOR_STYLES[color] ?? COLOR_STYLES.indigo;
    const tile = TILE_SIZES[size];
    // 타일은 무채색(흰 바탕·얇은 선·회색 아이콘)이고, 고른 색은 오른쪽 아래 작은 점으로만 보인다.
    return (
        <span className={`relative inline-flex shrink-0 items-center justify-center bg-white text-slate-600 ring-1 ring-inset ring-slate-200 ${tile.box}`}>
            <ProjectGlyph icon={icon} size={tile.icon} weight="regular" />
            <span aria-hidden="true" className={`absolute -right-0.5 -bottom-0.5 rounded-full ring-2 ring-white ${tile.dot} ${style.swatch}`} />
        </span>
    );
}

// 아이콘·색 고르기. 고른 값은 위쪽 미리보기와 버튼 테두리로 보여 준다.
export function ProjectAppearancePicker({icon, color, name, disabled = false, onIconChange, onColorChange}: {
    icon: ProjectIconName;
    color: ProjectColor;
    name: string;
    disabled?: boolean;
    onIconChange: (icon: ProjectIconName) => void;
    onColorChange: (color: ProjectColor) => void;
}) {
    const iconLabel = PROJECT_ICONS.find((item) => item.name === icon)?.label ?? '';

    return (
        <div className="space-y-4">
            <div className="flex items-center gap-3 rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                <ProjectIcon icon={icon} color={color} size="lg" />
                <div className="min-w-0">
                    <p className="truncate text-sm font-semibold text-slate-900">{name.trim() || '프로젝트 이름'}</p>
                    <p className="text-xs text-slate-500">
                        {iconLabel} · {COLOR_STYLES[color].label}
                    </p>
                </div>
            </div>
            <fieldset disabled={disabled}>
                <legend className="mb-2 text-sm font-medium text-slate-700">아이콘</legend>
                <div className="grid grid-cols-6 gap-1.5">
                    {PROJECT_ICONS.map((item) => {
                        const selected = item.name === icon;
                        return (
                            <button
                                key={item.name}
                                type="button"
                                title={item.label}
                                aria-label={`아이콘 ${item.label}`}
                                aria-pressed={selected}
                                onClick={() => onIconChange(item.name)}
                                className={`flex aspect-square items-center justify-center rounded-lg border transition disabled:cursor-not-allowed disabled:opacity-60 ${
                                    selected ? 'border-slate-800 bg-slate-50 text-slate-900' : 'border-slate-200 bg-white text-slate-500 hover:border-slate-300 hover:text-slate-800'
                                }`}
                            >
                                <ProjectGlyph icon={item.name} size={20} />
                            </button>
                        );
                    })}
                </div>
            </fieldset>
            <fieldset disabled={disabled}>
                <legend className="mb-2 text-sm font-medium text-slate-700">색</legend>
                <div className="grid grid-cols-8 gap-1.5">
                    {PROJECT_COLORS.map((item) => {
                        const selected = item === color;
                        return (
                            <button
                                key={item}
                                type="button"
                                title={COLOR_STYLES[item].label}
                                aria-label={`색 ${COLOR_STYLES[item].label}`}
                                aria-pressed={selected}
                                onClick={() => onColorChange(item)}
                                className={`aspect-square w-full max-w-7 rounded-full transition disabled:cursor-not-allowed disabled:opacity-60 ${COLOR_STYLES[item].swatch} ${
                                    selected ? 'ring-2 ring-slate-900 ring-offset-2' : 'ring-1 ring-black/5 hover:scale-110'
                                }`}
                            />
                        );
                    })}
                </div>
            </fieldset>
        </div>
    );
}
