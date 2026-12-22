import api from '../api/axios';

export type AdminUsersScope = 'tenant' | 'system';

/**
 * The admin user surface has two canonical target scopes. The UI already
 * splits the pages (`/admin/tenant/users` and `/admin/system/users`), so the
 * service derives the API base from the current page unless a caller passes
 * the scope explicitly (tests, or a non-router caller).
 */
export function adminUsersScope(): AdminUsersScope {
  if (typeof window !== 'undefined' && window.location.pathname.startsWith('/admin/system')) {
    return 'system';
  }
  return 'tenant';
}

export function adminUsersBase(scope: AdminUsersScope = adminUsersScope()): string {
  return scope === 'system' ? '/admin/system/users' : '/admin/users';
}

export async function getCurrentUser(): Promise<User> {
  // Canonical identity path; `/users/me` is the old-path one-release alias.
  const response = await api.get<User>('/me');
  return response.data;
}

export interface UserProfileLink {
  kind: string;
  url: string;
  label?: string;
}

/**
 * Read-only family profile envelope (Plan 85 / ADR-0081). Health projects the
 * `users` row; `avatarUrl` is null and `details` carries only account context,
 * never clinical data.
 */
export interface UserProfileEnvelope {
  schemaVersion: number;
  userId: string;
  displayName: string;
  fullName: string;
  email: string;
  avatarUrl: string | null;
  bio: string;
  timezone: string | null;
  links: UserProfileLink[];
  details: Record<string, unknown>;
  updatedAt: string;
}

export async function getMyProfile(): Promise<UserProfileEnvelope> {
  const response = await api.get<UserProfileEnvelope>('/me/profile');
  return response.data;
}

export async function getUser(userId: string, scope?: AdminUsersScope): Promise<User> {
  const response = await api.get<User>(`${adminUsersBase(scope)}/${userId}`);
  return response.data;
}

export async function updateUser(
  userId: string,
  userData: Partial<User>,
  scope?: AdminUsersScope,
): Promise<User> {
  const response = await api.put<User>(`${adminUsersBase(scope)}/${userId}`, userData);
  return response.data;
}

export async function deleteUser(
  userId: string,
  scope?: AdminUsersScope,
): Promise<{ message: string }> {
  const response = await api.delete<{ message: string }>(
    `${adminUsersBase(scope)}/${userId}`,
  );
  return response.data;
}

export async function listUsers(scope?: AdminUsersScope): Promise<User[]> {
  const response = await api.get<User[]>(adminUsersBase(scope));
  return response.data;
}

export async function createUser(
  userData: any,
  scope?: AdminUsersScope,
): Promise<User> {
  const response = await api.post<User>(adminUsersBase(scope), userData);
  return response.data;
}

export type UserRole = 'SYSTEM_ADMIN' | 'ADMIN' | 'MANAGER' | 'USER';

export interface User {
  id: string;
  email: string;
  role: UserRole;
  tenant_id: string;
  is_active?: boolean;
  mfa_enabled?: boolean;
  mfa_enforced?: boolean;
  settings: {
    preferred_units?: {
      weight: string;
      height: string;
      glucose: string;
    };
    ai_config?: {
      ocr?: {
        provider?: string;
        api_key?: string;
        api_base?: string;
        model?: string;
      };
      nlp?: {
        provider?: string;
        api_key?: string;
        api_base?: string;
        model?: string;
      };
    };
  };
}
