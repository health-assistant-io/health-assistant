import { PersonaEditorPage } from '../../components/settings/personas/PersonaEditorPage';
import { PersonaListPage } from '../../components/settings/personas/PersonaListPage';

/**
 * Tenant and system persona administration (plan 87c §4.10). Both surfaces
 * share the user editor; the scope selects the admin router, the default
 * copy, the tool-ceiling editor and the step-up-protected lifecycle.
 */
export function PersonasAdmin({ scope }: { scope: 'tenant' | 'system' }) {
  return <PersonaListPage scope={scope} />;
}

export function PersonaAdminEditor({ scope }: { scope: 'tenant' | 'system' }) {
  return <PersonaEditorPage scope={scope} />;
}
