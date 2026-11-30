// Vite 빌드 설정: React·Tailwind 플러그인, 빌드 결과는 dist/(index.html + 해시 이름 assets/).
// 개발 서버는 /api 요청을 로컬 HTTPS 프록시(기본 https://localhost, FOLQENA_API_URL로 변경)로 넘긴다.
import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import {defineConfig, loadEnv} from 'vite';

// 실행 모드의 환경값을 읽어 설정을 만든다.
export default defineConfig(({mode}) => {
    const env = loadEnv(mode, '.', 'FOLQENA_');
    return {
        plugins: [react(), tailwindcss()],
        build: {
            outDir: 'dist',
            emptyOutDir: true,
            sourcemap: false,
        },
        server: {
            proxy: {
                '/api': {
                    target: env.FOLQENA_API_URL || 'https://localhost',
                    secure: false,
                },
            },
        },
    };
});
