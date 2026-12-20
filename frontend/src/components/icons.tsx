// 화면에서 쓰는 아이콘. Phosphor Icons(MIT, @phosphor-icons/react 2.1.10)의 SVG 컴포넌트를 쓴다.
// 화면 코드가 라이브러리 이름에 묶이지 않도록 용도 이름(FolderIcon 등)으로 다시 내보낸다.
// 모두 currentColor로 그리고 aria-hidden이다. 뜻은 옆 글자나 버튼 aria-label이 전한다.
import {
    ArrowClockwise,
    ArrowDownRight,
    ArrowsLeftRight,
    ArrowUpRight,
    CaretLeft,
    CaretRight,
    CaretUpDown,
    ChartBar,
    ChatCircleText,
    Check,
    Copy,
    Cpu,
    DownloadSimple,
    FileText,
    Folder,
    GearSix,
    House,
    type Icon as PhosphorIcon,
    type IconWeight,
    Lightning,
    List,
    MagnifyingGlass,
    PaperPlaneRight,
    Plus,
    Pulse,
    Rows,
    ShieldCheck,
    SignOut,
    Sparkle,
    SquaresFour,
    Star,
    Stop,
    Tag,
    ThumbsDown,
    ThumbsUp,
    Trash,
    UploadSimple,
    User,
    Users,
    Warning,
    X,
} from '@phosphor-icons/react';

export type IconProps = {size?: number; className?: string; weight?: IconWeight};

// Phosphor 컴포넌트 하나를 화면 기본값(18px·regular·aria-hidden)으로 그린다.
function draw(Glyph: PhosphorIcon, {size = 18, className, weight = 'regular'}: IconProps) {
    return <Glyph size={size} className={className} weight={weight} aria-hidden="true" />;
}

// 폴더(프로젝트 목록).
export function FolderIcon(props: IconProps) {
    return draw(Folder, props);
}

// 집(프로젝트 개요).
export function HomeIcon(props: IconProps) {
    return draw(House, props);
}

// 문서(파일).
export function FileIcon(props: IconProps) {
    return draw(FileText, props);
}

// 말풍선(채팅).
export function ChatIcon(props: IconProps) {
    return draw(ChatCircleText, props);
}

// 꼬리표(연관 키워드).
export function TagIcon(props: IconProps) {
    return draw(Tag, props);
}

// 톱니(설정).
export function SettingsIcon(props: IconProps) {
    return draw(GearSix, props);
}

// 사람들(구성원·사용자).
export function UsersIcon(props: IconProps) {
    return draw(Users, props);
}

// 막대 그래프(사용량).
export function ChartIcon(props: IconProps) {
    return draw(ChartBar, props);
}

// 칩(답변 모델).
export function ChipIcon(props: IconProps) {
    return draw(Cpu, props);
}

// 방패(감사 기록).
export function ShieldIcon(props: IconProps) {
    return draw(ShieldCheck, props);
}

// 나가기(로그아웃).
export function LogoutIcon(props: IconProps) {
    return draw(SignOut, props);
}

// 위 화살표(업로드).
export function UploadIcon(props: IconProps) {
    return draw(UploadSimple, props);
}

// 아래 화살표(받기).
export function DownloadIcon(props: IconProps) {
    return draw(DownloadSimple, props);
}

// 돋보기(검색·분석 결과).
export function SearchIcon(props: IconProps) {
    return draw(MagnifyingGlass, props);
}

// 반짝임(AI 답변·제안).
export function SparkIcon(props: IconProps) {
    return draw(Sparkle, props);
}

// 되돌리기(다시 처리·새로고침).
export function RefreshIcon(props: IconProps) {
    return draw(ArrowClockwise, props);
}

// 휴지통(삭제).
export function TrashIcon(props: IconProps) {
    return draw(Trash, props);
}

// 더하기(만들기).
export function PlusIcon(props: IconProps) {
    return draw(Plus, props);
}

// 보내기(채팅 전송).
export function SendIcon(props: IconProps) {
    return draw(PaperPlaneRight, props);
}

// 사람(계정).
export function UserIcon(props: IconProps) {
    return draw(User, props);
}

// 메뉴(좁은 화면).
export function MenuIcon(props: IconProps) {
    return draw(List, props);
}

// 왼쪽 꺾쇠(뒤로).
export function BackIcon(props: IconProps) {
    return draw(CaretLeft, props);
}

// 엑스(닫기·지우기).
export function CloseIcon(props: IconProps) {
    return draw(X, props);
}

// 별(즐겨찾기). filled면 속을 채운다.
export function StarIcon({filled = false, ...props}: IconProps & {filled?: boolean}) {
    return draw(Star, {...props, weight: filled ? 'fill' : props.weight});
}

// 위아래 꺾쇠(전환기 열기).
export function ChevronUpDownIcon(props: IconProps) {
    return draw(CaretUpDown, props);
}

// 오른쪽 꺾쇠(경로 구분·이동).
export function ChevronRightIcon(props: IconProps) {
    return draw(CaretRight, props);
}

// 체크(선택됨).
export function CheckIcon(props: IconProps) {
    return draw(Check, props);
}

// 경고 삼각형(실패·주의).
export function WarningIcon(props: IconProps) {
    return draw(Warning, props);
}

// 바둑판(카드 보기).
export function GridIcon(props: IconProps) {
    return draw(SquaresFour, props);
}

// 줄 목록(표 보기).
export function ListIcon(props: IconProps) {
    return draw(Rows, props);
}

// 번개(실행 수).
export function BoltIcon(props: IconProps) {
    return draw(Lightning, props);
}

// 오른쪽 위 화살표(증가).
export function TrendUpIcon(props: IconProps) {
    return draw(ArrowUpRight, props);
}

// 오른쪽 아래 화살표(감소).
export function TrendDownIcon(props: IconProps) {
    return draw(ArrowDownRight, props);
}

// 맥박(시스템 상태).
export function PulseIcon(props: IconProps) {
    return draw(Pulse, props);
}

// 겹친 사각형(답변 복사).
export function CopyIcon(props: IconProps) {
    return draw(Copy, props);
}

// 채운 사각형(답변 받기 멈춤).
export function StopIcon(props: IconProps) {
    return draw(Stop, props);
}

// 엄지 위·아래(답변 평가).
export function ThumbUpIcon(props: IconProps) {
    return draw(ThumbsUp, props);
}

export function ThumbDownIcon(props: IconProps) {
    return draw(ThumbsDown, props);
}

// 좌우 화살표(두 문서 비교·앞뒤 바꾸기).
export function CompareIcon(props: IconProps) {
    return draw(ArrowsLeftRight, props);
}
