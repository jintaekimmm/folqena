// 화면 진입점: 로그인 상태 제공자와 경로를 붙여 #root에 그린다.
import {StrictMode} from 'react';
import {createRoot} from 'react-dom/client';
import {BrowserRouter} from 'react-router';

import App from './App';
import {AuthProvider} from './auth';
import {ToastProvider} from './components/toast';
import './styles.css';

const root = document.getElementById('root');
if (!root) {
    throw new Error('ROOT_ELEMENT_MISSING');
}

createRoot(root).render(
    <StrictMode>
        <AuthProvider>
            <ToastProvider>
                <BrowserRouter>
                    <App />
                </BrowserRouter>
            </ToastProvider>
        </AuthProvider>
    </StrictMode>,
);
