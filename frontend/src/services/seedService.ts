import api from '../api/axios';

/**
 * Download the running instance's global taxonomy/anatomy/catalog as a ZIP of
 * seed-format JSON files (SYSTEM_ADMIN only). The maintainer transfers the ZIP
 * to their dev machine and unpacks it into a loose seed tree (via
 * scripts/unpack_seeds_zip.py), then reviews the changes under it.
 *
 * Read-only on the server — never writes the catalog authoring home.
 */
export async function downloadSeedsZip(filename = 'health-assistant-seed-pack.zip'): Promise<void> {
  const response = await api.get('/admin/seeds/export.zip', {
    responseType: 'blob',
  });
  const blob = response.data as Blob;
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return;
  }
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  window.URL.revokeObjectURL(url);
  document.body.removeChild(a);
}
