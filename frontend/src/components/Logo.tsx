// Folqena 로고(접힌 문서 위 F와 반짝임). 그라데이션 id가 겹치지 않게 사용처마다 새 id를 쓴다.
import {useId} from 'react';

// 로고 표시. size는 한 변 픽셀이다.
export default function Logo({size = 32}: {size?: number}) {
    const gradient = `folqena-${useId().replace(/:/g, '')}`;
    return (
        <svg width={size} height={size} viewBox="0 0 64 64" role="img" aria-label="Folqena 로고" className="shrink-0">
            <defs>
                <linearGradient id={gradient} x1="0" y1="0" x2="1" y2="1">
                    <stop offset="0" stopColor="#3f3f46" />
                    <stop offset="1" stopColor="#09090b" />
                </linearGradient>
            </defs>
            <rect width="64" height="64" rx="16" fill={`url(#${gradient})`} />
            <path d="M19 13h19l11 11v25a4 4 0 0 1-4 4H19a4 4 0 0 1-4-4V17a4 4 0 0 1 4-4z" fill="#fff" fillOpacity=".16" />
            <path d="M38 13v8a3 3 0 0 0 3 3h8" fill="none" stroke="#fff" strokeOpacity=".45" strokeWidth="2" />
            <path d="M24 22h12M24 31h9M24 22v22" fill="none" stroke="#fff" strokeWidth="5" strokeLinecap="round" strokeLinejoin="round" />
            <path d="M44 36l1.9 5.1L51 43l-5.1 1.9L44 50l-1.9-5.1L37 43l5.1-1.9z" fill="#fff" />
        </svg>
    );
}
