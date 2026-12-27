import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { toast } from 'react-toastify';
import {
  Users,
  UserPlus,
  CheckCircle2,
  Trash2,
  X,
  Save,
  ChevronRight,
  ShieldCheck,
  ShieldOff
} from 'lucide-react';
import { listUsers, deleteUser, createUser, User as UserType, UserRole } from '../../services/userService';
import { setUserMfaEnforced } from '../../services/mfaService';
import { useUIStore } from '../../store/slices/uiSlice';
import { useAuthStore } from '../../store/slices/authSlice';
import { PageHeader } from '../../components/ui/PageHeader';
import { StickyToolbar } from '../../components/ui/StickyToolbar';
import { apiDetail } from '../../api/axios';

const ROLE_OPTIONS: { value: UserRole; label: string; color: string }[] = [
  { value: 'SYSTEM_ADMIN', label: 'common.role_system_admin', color: 'text-purple-600 dark:text-purple-300 bg-purple-50 dark:bg-purple-900/20' },
  { value: 'ADMIN', label: 'common.role_admin', color: 'text-red-700 dark:text-red-300 bg-red-50 dark:bg-red-900/20' },
  { value: 'MANAGER', label: 'common.role_manager', color: 'text-blue-600 dark:text-blue-300 bg-blue-50 dark:bg-blue-900/20' },
  { value: 'USER', label: 'common.role_user', color: 'text-gray-600 dark:text-gray-200 bg-gray-50 dark:bg-gray-700/20' }
];

function UserManagement() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [users, setUsers] = useState<UserType[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  const [createFormData, setCreateFormData] = useState({
    email: '',
    password: '',
    role: 'USER' as UserRole
  });

  const showConfirmation = useUIStore(state => state.showConfirmation);
  const currentUser = useAuthStore(state => state.user);

  const fetchUsers = async () => {
    try {
      setLoadError(null);
      const data = await listUsers();
      setUsers(data);
    } catch (err) {
      setLoadError(apiDetail(err) || t('admin.load_users_failed'));
    }
  };

  useEffect(() => {
    const loadData = async () => {
      setIsLoading(true);
      await fetchUsers();
      setIsLoading(false);
    };
    loadData();
  }, []);

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (creating) return;
    setCreating(true);
    setCreateError(null);
    try {
      const payload: any = { ...createFormData };
      if (currentUser?.tenant_id) {
        payload.tenant_id = currentUser.tenant_id;
      }

      await createUser(payload);
      await fetchUsers();
      setIsCreateModalOpen(false);
      setCreateFormData({ email: '', password: '', role: 'USER' });
      toast.success(t('admin.user_created'));
    } catch (err) {
      const detail = apiDetail(err) || t('admin.user_create_failed');
      setCreateError(detail);
      toast.error(detail);
    } finally {
      setCreating(false);
    }
  };

  const handleDeleteUser = (user: UserType) => {
    if (user.id === currentUser?.id) {
      toast.error(t('admin.cannot_delete_self'));
      return;
    }

    showConfirmation({
      title: t('admin.delete_user_title'),
      message: t('admin.delete_user_confirm', { email: user.email }),
      confirmLabel: t('common.delete'),
      confirmVariant: 'danger',
      onConfirm: async () => {
        try {
          await deleteUser(user.id);
          fetchUsers();
        } catch (err) {
          toast.error(apiDetail(err) || t('admin.delete_user_failed'));
        }
      }
    });
  };

  const goToDetail = (userId: string) => {
    const basePath = location.pathname.startsWith('/admin/system') ? '/admin/system/users' : '/admin/tenant/users';
    navigate(`${basePath}/${userId}`);
  };

  // H5: only ADMIN / SYSTEM_ADMIN may force MFA (the backend PATCH
  // /admin/tenants/{tid}/users/{uid}/mfa gate mirrors this).
  const canManageMfa = currentUser?.role === 'ADMIN' || currentUser?.role === 'SYSTEM_ADMIN';

  const toggleMfa = (user: UserType) => {
    const target = user.tenant_id || currentUser?.tenant_id;
    if (!target) return;
    const enforce = !user.mfa_enforced;
    showConfirmation({
      title: enforce
        ? t('admin.mfa_require_title', 'Require two-factor authentication')
        : t('admin.mfa_release_title', 'Release MFA requirement'),
      message: enforce
        ? t('admin.mfa_require_confirm', { email: user.email, defaultValue: 'Require {{email}} to enroll an authenticator app at their next sign-in?' })
        : t('admin.mfa_release_confirm', { email: user.email, defaultValue: 'Stop requiring MFA for {{email}}? Any enrolled authenticator keeps working.' }),
      confirmLabel: enforce ? t('admin.mfa_require', 'Require MFA') : t('common.save', 'Release'),
      confirmVariant: enforce ? 'primary' : 'danger',
      onConfirm: async () => {
        try {
          await setUserMfaEnforced(target, user.id, enforce);
          await fetchUsers();
          toast.success(enforce ? t('admin.mfa_required_toast', 'MFA required at next sign-in') : t('admin.mfa_released_toast', 'MFA requirement released'));
        } catch (err) {
          console.error('Failed to update MFA policy:', err);
          toast.error(t('admin.mfa_policy_failed', 'Could not update the MFA policy.'));
        }
      }
    });
  };

  if (isLoading) {
    return <div className="flex items-center justify-center h-full text-muted-fg">{t('admin.loading_users')}</div>;
  }

  return (
    <div className="space-y-6 pb-20">
      <PageHeader
        title={t('admin.user_management')}
        subtitle={t('admin.user_management_subtitle')}
        icon={<Users className="w-8 h-8" />}
      />

      <StickyToolbar
        actions={
          <button
            onClick={() => setIsCreateModalOpen(true)}
            className="flex items-center space-x-2 px-6 py-2.5 bg-blue-600 text-white rounded-xl hover:bg-blue-700 transition-all shadow-lg shadow-blue-200/50 dark:shadow-none font-bold active:scale-95"
          >
            <UserPlus className="w-4 h-4" />
            <span>{t('admin.add_user')}</span>
          </button>
        }
      />

      <div className="bg-white dark:bg-dark-surface rounded-3xl shadow-xs border border-gray-100 dark:border-dark-border overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-gray-50/50 dark:bg-dark-bg/50 border-b border-gray-100 dark:border-dark-border">
                <th className="px-6 py-4 text-xs font-black uppercase tracking-wider text-muted-fg">{t('admin.user')}</th>
                <th className="px-6 py-4 text-xs font-black uppercase tracking-wider text-muted-fg">{t('admin.role')}</th>
                <th className="px-6 py-4 text-xs font-black uppercase tracking-wider text-muted-fg">{t('admin.status')}</th>
                <th className="px-6 py-4 text-xs font-black uppercase tracking-wider text-muted-fg">{t('admin.mfa_column', 'MFA')}</th>
                <th className="px-6 py-4 text-xs font-black uppercase tracking-wider text-muted-fg text-right">{t('common.actions')}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-50 dark:divide-dark-border">
              {loadError && (
                <tr>
                  <td colSpan={5} className="px-6 py-10 text-center">
                    <p role="alert" className="mb-3 text-sm font-semibold text-red-700 dark:text-red-400">{loadError}</p>
                    <button
                      type="button"
                      onClick={() => { setIsLoading(true); void fetchUsers().finally(() => setIsLoading(false)); }}
                      className="rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-bold text-white"
                    >
                      {t('common.retry', { defaultValue: 'Retry' })}
                    </button>
                  </td>
                </tr>
              )}
              {!loadError && users.length === 0 && (
                <tr>
                  <td colSpan={5} className="px-6 py-10 text-center text-sm text-muted-fg">
                    {t('admin.no_users')}
                  </td>
                </tr>
              )}
              {users.map((user) => (
                <tr key={user.id} className="hover:bg-gray-50/30 dark:hover:bg-dark-bg/30 transition-colors group">
                  <td className="px-6 py-4">
                    <button
                      type="button"
                      onClick={() => goToDetail(user.id)}
                      className="flex items-center space-x-3 text-left group/name"
                      title={t('common.view_details')}
                    >
                      <div className="w-10 h-10 rounded-full bg-linear-to-br from-blue-500 to-indigo-600 flex items-center justify-center text-white font-bold shadow-xs">
                        {user.email[0].toUpperCase()}
                      </div>
                      <div>
                        <p className="font-bold text-brand-navy dark:text-dark-text group-hover/name:text-blue-600 dark:group-hover/name:text-blue-400 transition-colors">
                          {user.email}
                        </p>
                        <p className="text-[10px] text-muted-fg font-mono uppercase tracking-tighter">{user.id.substring(0, 8)}...</p>
                      </div>
                      <ChevronRight className="w-4 h-4 text-muted-fg group-hover/name:text-blue-500 transition-colors" />
                    </button>
                  </td>
                  <td className="px-6 py-4">
                    <span className={`inline-flex items-center px-3 py-1 rounded-full text-xs font-black uppercase tracking-wide ${
                      ROLE_OPTIONS.find(r => r.value === user.role)?.color || 'bg-gray-100 text-gray-600'
                    }`}>
                      {t(ROLE_OPTIONS.find(r => r.value === user.role)?.label || 'USER')}
                    </span>
                  </td>
                  <td className="px-6 py-4">
                    <div className="flex items-center space-x-2">
                      <CheckCircle2 className="w-4 h-4 text-green-700 dark:text-green-400" />
                      <span className="text-sm text-muted-fg dark:text-dark-muted font-medium">{t('admin.active')}</span>
                    </div>
                  </td>
                  <td className="px-6 py-4">
                    {user.mfa_enforced ? (
                      <span
                        className="inline-flex items-center px-3 py-1 rounded-full text-xs font-black uppercase tracking-wide bg-amber-50 text-amber-700 dark:bg-amber-900/20 dark:text-amber-400"
                        title={t('admin.mfa_required_hint', 'MFA required at next sign-in')}
                      >
                        <ShieldCheck className="w-3 h-3 mr-1" />
                        {t('admin.mfa_required_badge', 'Required')}
                      </span>
                    ) : user.mfa_enabled ? (
                      <span className="inline-flex items-center px-3 py-1 rounded-full text-xs font-black uppercase tracking-wide bg-green-50 text-green-700 dark:bg-green-900/20 dark:text-green-400">
                        <ShieldCheck className="w-3 h-3 mr-1" />
                        {t('admin.mfa_enabled_badge', 'On')}
                      </span>
                    ) : (
                      <span className="text-xs font-black uppercase tracking-wide text-muted-fg">
                        {t('admin.mfa_off_badge', 'Off')}
                      </span>
                    )}
                  </td>
                  <td className="px-6 py-4 text-right">
                    <div className="flex items-center justify-end space-x-1 opacity-0 group-hover:opacity-100 transition-opacity">
                      {canManageMfa && (
                        <button
                          onClick={() => toggleMfa(user)}
                          className={`p-2 rounded-xl transition-all ${user.mfa_enforced
                            ? 'text-amber-700 dark:text-amber-400 hover:text-amber-600 hover:bg-amber-50 dark:hover:bg-amber-900/20'
                            : 'text-muted-fg hover:text-blue-600 hover:bg-blue-50 dark:hover:bg-blue-900/20'}`}
                          title={user.mfa_enforced
                            ? t('admin.mfa_release', 'Release MFA requirement')
                            : t('admin.mfa_require', 'Require MFA')}
                        >
                          {user.mfa_enforced ? <ShieldOff className="w-4 h-4" /> : <ShieldCheck className="w-4 h-4" />}
                        </button>
                      )}
                      <button
                        onClick={() => handleDeleteUser(user)}
                        className="p-2 text-muted-fg hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-900/20 rounded-xl transition-all"
                        title={t('common.delete')}
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Create User Modal */}
      {isCreateModalOpen && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-xs flex items-center justify-center z-modal p-4 animate-in fade-in duration-200">
          <div className="bg-white dark:bg-dark-surface rounded-3xl w-full max-w-md shadow-2xl overflow-hidden animate-in zoom-in-95 duration-200">
            <div className="px-8 py-6 border-b border-gray-100 dark:border-dark-border flex justify-between items-center bg-gray-50/50 dark:bg-dark-bg/50">
              <div>
                <h2 className="text-xl font-bold text-brand-navy dark:text-dark-text">{t('admin.add_user')}</h2>
                <p className="mt-1 text-xs text-muted-fg">{t('admin.create_user_subtitle')}</p>
              </div>
              <button onClick={() => setIsCreateModalOpen(false)} className="p-2 hover:bg-gray-100 dark:hover:bg-dark-border rounded-full transition-colors text-muted-fg">
                <X className="w-5 h-5" />
              </button>
            </div>

            <form onSubmit={handleCreateUser} className="p-8 space-y-4">
              <div>
                <label className="block text-xs font-black text-muted-fg uppercase tracking-widest mb-2">{t('admin.email_address')}</label>
                <input
                  type="email"
                  required
                  className="w-full px-5 py-3 bg-gray-50 dark:bg-dark-bg border border-gray-100 dark:border-dark-border rounded-2xl outline-hidden focus:ring-2 focus:ring-blue-500/20 dark:text-dark-text"
                  value={createFormData.email}
                  onChange={(e) => setCreateFormData({ ...createFormData, email: e.target.value })}
                  placeholder="e.g. spouse@example.com"
                />
              </div>

              <div>
                <label className="block text-xs font-black text-muted-fg uppercase tracking-widest mb-2">{t('admin.temporary_password')}</label>
                <input
                  type="password"
                  required
                  minLength={8}
                  className="w-full px-5 py-3 bg-gray-50 dark:bg-dark-bg border border-gray-100 dark:border-dark-border rounded-2xl outline-hidden focus:ring-2 focus:ring-blue-500/20 dark:text-dark-text"
                  value={createFormData.password}
                  onChange={(e) => setCreateFormData({ ...createFormData, password: e.target.value })}
                />
              </div>

              <div>
                <label className="block text-xs font-black text-muted-fg uppercase tracking-widest mb-2">{t('admin.role')}</label>
                <select
                  aria-label={t('admin.role')}
                  className="w-full px-5 py-3 bg-gray-50 dark:bg-dark-bg border border-gray-100 dark:border-dark-border rounded-2xl outline-hidden focus:ring-2 focus:ring-blue-500/20 dark:text-dark-text"
                  value={createFormData.role}
                  onChange={(e) => setCreateFormData({ ...createFormData, role: e.target.value as UserRole })}
                >
                  {ROLE_OPTIONS.filter(r => r.value !== 'SYSTEM_ADMIN').map(r => (
                    <option key={r.value} value={r.value}>{t(r.label)}</option>
                  ))}
                </select>
              </div>

              {createError && (
                <p role="alert" className="rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs font-semibold text-red-700 dark:text-red-400 dark:border-red-800 dark:bg-red-900/20 dark:text-red-300">
                  {createError}
                </p>
              )}

              <div className="pt-6 flex space-x-3">
                <button
                  type="button"
                  onClick={() => setIsCreateModalOpen(false)}
                  className="flex-1 px-4 py-3 border border-gray-200 dark:border-dark-border rounded-xl hover:bg-gray-50 dark:hover:bg-dark-border transition-colors font-bold text-gray-600 dark:text-dark-muted"
                >
                  {t('common.cancel')}
                </button>
                <button
                  type="submit"
                  disabled={creating}
                  className="flex-1 px-4 py-3 bg-brand-cyan text-white rounded-xl hover:bg-brand-cyan-hover transition-all font-bold flex items-center justify-center space-x-2 shadow-lg shadow-blue-200 dark:shadow-none disabled:opacity-60"
                >
                  <Save className="w-4 h-4" />
                  <span>{creating ? t('common.saving') : t('common.save')}</span>
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}

export default UserManagement;
