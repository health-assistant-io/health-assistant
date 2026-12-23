import { db, PendingSync } from './db';
import axios from 'axios';
import { isQueueableOfflineRequest, OfflineUnsupportedError, OFFLINE_QUEUE_MAX_ENTRIES, OFFLINE_QUEUE_TTL_MS } from './offlineQueuePolicy';

let isSyncingQueue = false;

// Create a background instance that DOES NOT have the offline-intercepting middleware
const backgroundApi = axios.create({
  baseURL: import.meta.env.VITE_API_URL || '/api/v1',
  withCredentials: true, // §10 cookie session
  headers: {
    'Content-Type': 'application/json',
  },
});

// §10 (plan 16 H3): cookie session — no Authorization header from storage.
// Non-safe requests echo the readable ha_csrf cookie (double-submit).
function csrfToken(): string | null {
  const prefix = 'ha_csrf=';
  const match = document.cookie.split('; ').find((part) => part.startsWith(prefix));
  return match ? decodeURIComponent(match.slice(prefix.length)) : null;
}

backgroundApi.interceptors.request.use(async (config) => {
  const method = (config.method || 'get').toLowerCase();
  if (!['get', 'head', 'options'].includes(method)) {
    const csrf = csrfToken();
    if (csrf) {
      config.headers['X-CSRF-Token'] = csrf;
    }
  }
  return config;
});

// Add 401 retry to background instance so sync works after the access
// cookie expires (rotate the refresh cookie once, then replay).
backgroundApi.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config;
    if (error.response?.status === 401 && !originalRequest._retry) {
      originalRequest._retry = true;
      try {
        // §10: cookie-based refresh — the HttpOnly ha_refresh cookie is
        // the credential (no body, no storage).
        const response = await axios.post(
          `${backgroundApi.defaults.baseURL}/auth/refresh`,
          undefined,
          { withCredentials: true },
        );
        if (response.status >= 400) throw new Error();
        return backgroundApi(originalRequest);
      } catch {
        return Promise.reject(error);
      }
    }
    return Promise.reject(error);
  }
);

export const offlineService = {
  /**
   * Add a request to the pending sync queue
   */
  addToQueue: async (config: any) => {
    if (!isQueueableOfflineRequest(config)) {
      throw new OfflineUnsupportedError();
    }
    const now = Date.now();
    // Expire old queued PHI and keep a bounded queue.
    await db.pendingSync.where('timestamp').below(now - OFFLINE_QUEUE_TTL_MS).delete();
    const count = await db.pendingSync.count();
    if (count >= OFFLINE_QUEUE_MAX_ENTRIES) {
      throw new OfflineUnsupportedError('Offline queue is full; reconnect to sync first');
    }
    let data = config.data;
    if (typeof data === 'string') {
      try { data = JSON.parse(data); } catch { data = undefined; }
    }
    const pending: PendingSync = {
      method: (config.method || 'POST').toUpperCase(),
      url: config.url || '',
      data,
      // Never persist CSRF/Authorization headers; backgroundApi re-adds CSRF.
      headers: {},
      timestamp: now,
      retries: 0,
      status: 'pending'
    };
    await db.pendingSync.add(pending);
  },

  /**
   * Process all pending requests in the queue
   */
  processQueue: async () => {
    if (!navigator.onLine) return;

    // Use a lock to prevent concurrent sync processes
    if (isSyncingQueue) return;
    isSyncingQueue = true;

    try {
      const now = Date.now();
      await db.pendingSync.where('timestamp').below(now - OFFLINE_QUEUE_TTL_MS).delete();
      // Recover rows interrupted while syncing before the browser closed.
      await db.pendingSync.where('status').equals('syncing').modify({ status: 'pending' });
      const pending = await db.pendingSync
        .where('status')
        .equals('pending')
        .sortBy('timestamp');

      if (pending.length === 0) {
        isSyncingQueue = false;
        return;
      }


      for (const item of pending) {
        try {
          await db.pendingSync.update(item.id!, { status: 'syncing' });

          await backgroundApi({
            method: item.method,
            url: item.url,
            data: item.data,
            // Never replay persisted headers from older queue rows (CSRF is re-added by backgroundApi).
            headers: {},
          });
          
          await db.pendingSync.delete(item.id!);
        } catch (error) {
          console.warn('Offline sync request failed');
          
          const status = (axios.isAxiosError(error) && error.response && error.response.status < 500) 
            ? 'failed' 
            : 'pending';
            
          const nextRetries = (item.retries || 0) + 1;
          if (status === 'failed' || nextRetries >= 3) {
            await db.pendingSync.update(item.id!, { status: 'failed', retries: nextRetries, data: null });
          } else {
            await db.pendingSync.update(item.id!, { status, retries: nextRetries });
          }
          
          // If it failed because of server error, stop replaying the queue to preserve order
          if (status === 'pending') break;
        }
      }
    } finally {
      isSyncingQueue = false;
    }
  },

  /**
   * Save a local draft
   */
  saveDraft: async (id: string, type: 'examination' | 'note' | 'biomarker', data: any) => {
    await db.localDrafts.put({
      id,
      type,
      data,
      updatedAt: Date.now()
    });
  },

  /**
   * Get a local draft
   */
  getDraft: async (id: string) => {
    return await db.localDrafts.get(id);
  },

  /**
   * Delete a draft after successful submission
   */
  deleteDraft: async (id: string) => {
    await db.localDrafts.delete(id);
  }
};
