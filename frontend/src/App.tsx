// 경로 구성: 로그인 전에는 로그인 화면만, 로그인 뒤에는 프로젝트·채팅·관리 화면을 보여 준다.
import {Navigate, Route, Routes} from 'react-router';

import {useAuth} from './auth';
import Layout from './components/Layout';
import AccountPage from './pages/AccountPage';
import AuditPage from './pages/admin/AuditPage';
import ModelsPage from './pages/admin/ModelsPage';
import SearchCheckPage from './pages/SearchCheckPage';
import SystemSettingsPage from './pages/admin/SystemSettingsPage';
import SystemStatusPage from './pages/admin/SystemStatusPage';
import UsersPage from './pages/admin/UsersPage';
import AnalysisPage from './pages/AnalysisPage';
import ChatPage from './pages/ChatPage';
import ComparePage from './pages/ComparePage';
import FilesPage from './pages/FilesPage';
import KeywordsPage from './pages/KeywordsPage';
import LoginPage from './pages/LoginPage';
import MembersPage from './pages/MembersPage';
import OverviewPage from './pages/OverviewPage';
import ProjectLayout from './pages/ProjectLayout';
import ProjectSettingsPage from './pages/ProjectSettingsPage';
import ProjectsPage from './pages/ProjectsPage';
import UsagePage from './pages/UsagePage';

// 로그인 여부에 따라 경로를 고른다. 세션 확인 중에는 안내만 보여 준다.
export default function App() {
    const {user, checking} = useAuth();

    if (checking) {
        return <p className="p-8 text-sm text-slate-500">로그인 상태를 확인하는 중입니다.</p>;
    }
    if (!user) {
        return <LoginPage />;
    }

    return (
        <Routes>
            <Route element={<Layout />}>
                <Route index element={<ProjectsPage />} />
                <Route path="account" element={<AccountPage />} />
                <Route path="projects/:projectId" element={<ProjectLayout />}>
                    <Route index element={<OverviewPage />} />
                    <Route path="files" element={<FilesPage />} />
                    <Route path="files/compare" element={<ComparePage />} />
                    <Route path="files/:documentId" element={<AnalysisPage />} />
                    <Route path="chat" element={<ChatPage />} />
                    <Route path="chat/:conversationId" element={<ChatPage />} />
                    <Route path="keywords" element={<KeywordsPage />} />
                    <Route path="search" element={<SearchCheckPage />} />
                    <Route path="settings" element={<ProjectSettingsPage />} />
                    <Route path="members" element={<MembersPage />} />
                    <Route path="usage" element={<UsagePage />} />
                </Route>
                {user.is_system_admin && (
                    <>
                        <Route path="admin/users" element={<UsersPage />} />
                        <Route path="admin/models" element={<ModelsPage />} />
                        <Route path="admin/settings" element={<SystemSettingsPage />} />
                        <Route path="admin/status" element={<SystemStatusPage />} />
                        <Route path="admin/audit" element={<AuditPage />} />
                    </>
                )}
                <Route path="*" element={<Navigate to="/" replace />} />
            </Route>
        </Routes>
    );
}
